"""Hybrid search (dual FTS5 + CJK short-token fallback) and extensible semantic retrieval."""

from __future__ import annotations

import math
import re
from array import array
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import (
    Column,
    ColumnElement,
    Connection,
    Table,
    bindparam,
    func,
    literal_column,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sarcinator.db import transaction
from sarcinator.db.tables import embeddings, glossary_terms, scopes, summaries, units
from sarcinator.errors import ValidationError
from sarcinator.models import GlossaryTerm, Summary, Unit
from sarcinator.services._shared import resolve_scope_id, utc_now
from sarcinator.services.glossary import row_to_term
from sarcinator.services.memory import row_to_summary
from sarcinator.services.units import build_unit_filter_clauses, hydrate_units

_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")

_UNIT_FIELD_MAP = {
    "source": "source_text",
    "source_text": "source_text",
    "target": "target_text",
    "target_text": "target_text",
    "notes": "notes",
    "analysis": "analysis_text",
    "analysis_text": "analysis_text",
}


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol for pluggable local or API-based text embedding providers."""

    model_name: str

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one float embedding vector per input text."""
        ...


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _has_cjk(val: str) -> bool:
    return bool(_CJK_CHAR_RE.search(val))


def _build_match_clauses(
    *,
    table: Table,
    columns: list[Column[Any]],
    word_fts_table: str,
    trigram_fts_table: str,
    query: str,
) -> list[ColumnElement[bool]]:
    """
    Build SQLAlchemy WHERE clauses combining FTS5 (unicode61 + trigram) and LIKE fallback.

    - CJK tokens >= 3 chars use the trigram FTS5 index.
    - CJK tokens < 3 chars (where SQLite trigram cannot match) fall back to LIKE.
    - Latin/ASCII tokens >= 1 alnum char use unicode61 FTS5 (with LIKE for pure punctuation).
    """
    clean_query = query.strip()
    if not clean_query:
        raise ValidationError("Search query must be non-empty")

    col_names = " ".join(c.name for c in columns)
    col_filter = "{" + col_names + "} : "
    rowid_col = literal_column(f"{table.name}.rowid")
    clauses: list[ColumnElement[bool]] = []

    tokens = [t for t in clean_query.split() if t]
    for idx, tok in enumerate(tokens):
        param_name = f"fts_q_{idx}"
        if _has_cjk(tok):
            if len(tok) >= 3:
                fts_subq = (
                    select(literal_column("rowid"))
                    .select_from(text(trigram_fts_table))
                    .where(
                        text(f"{trigram_fts_table} MATCH :{param_name}").bindparams(
                            bindparam(param_name, value=col_filter + _fts_quote(tok))
                        )
                    )
                )
                clauses.append(rowid_col.in_(fts_subq))
            else:
                like_pattern = f"%{_escape_like(tok)}%"
                clauses.append(or_(*(c.like(like_pattern, escape="\\") for c in columns)))
        else:
            if any(ch.isalnum() for ch in tok):
                fts_subq = (
                    select(literal_column("rowid"))
                    .select_from(text(word_fts_table))
                    .where(
                        text(f"{word_fts_table} MATCH :{param_name}").bindparams(
                            bindparam(param_name, value=col_filter + _fts_quote(tok))
                        )
                    )
                )
                clauses.append(rowid_col.in_(fts_subq))
            else:
                like_pattern = f"%{_escape_like(tok)}%"
                clauses.append(or_(*(c.like(like_pattern, escape="\\") for c in columns)))

    return clauses


def _prepare_unit_search_clauses(
    conn: Connection,
    query: str,
    *,
    fields: tuple[str, ...] | list[str] = ("source", "target", "notes", "analysis"),
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    include_target: bool = True,
) -> list[ColumnElement[bool]]:
    resolved_cols: list[Column[Any]] = []
    seen_names: set[str] = set()
    for f in fields:
        col_name = _UNIT_FIELD_MAP.get(f)
        if col_name is None:
            raise ValidationError(f"Unsupported unit search field: {f!r}")
        if not include_target and col_name in ("target_text", "notes", "analysis_text"):
            continue
        if col_name not in seen_names:
            seen_names.add(col_name)
            resolved_cols.append(units.c[col_name])

    if not resolved_cols:
        resolved_cols = [units.c.source_text]

    match_clauses = _build_match_clauses(
        table=units,
        columns=resolved_cols,
        word_fts_table="units_fts_word",
        trigram_fts_table="units_fts_trigram",
        query=query,
    )
    filter_clauses = build_unit_filter_clauses(
        conn,
        scope=scope,
        flag=flag,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
    )
    return [*match_clauses, *filter_clauses]


def count_search_units(
    conn: Connection,
    query: str,
    *,
    fields: tuple[str, ...] | list[str] = ("source", "target", "notes", "analysis"),
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    include_target: bool = True,
) -> int:
    """Count translation units matching a search query and filters."""
    clauses = _prepare_unit_search_clauses(
        conn,
        query,
        fields=fields,
        scope=scope,
        flag=flag,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
        include_target=include_target,
    )
    stmt = (
        select(func.count())
        .select_from(units)
        .join(scopes, scopes.c.id == units.c.scope_id)
        .where(*clauses)
    )
    return int(conn.execute(stmt).scalar_one())


def search_units(
    conn: Connection,
    query: str,
    *,
    fields: tuple[str, ...] | list[str] = ("source", "target", "notes", "analysis"),
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    include_target: bool = True,
    limit: int = 25,
    offset: int = 0,
) -> list[Unit]:
    """Search translation units across source, target, and/or notes with optional filters and pagination."""
    if int(limit) < 0 or int(offset) < 0:
        raise ValidationError("limit and offset must be >= 0")

    clauses = _prepare_unit_search_clauses(
        conn,
        query,
        fields=fields,
        scope=scope,
        flag=flag,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
        include_target=include_target,
    )

    stmt = (
        select(units)
        .join(scopes, scopes.c.id == units.c.scope_id)
        .where(*clauses)
        .order_by(scopes.c.seq.asc(), units.c.seq.asc(), units.c.id.asc())
        .limit(int(limit))
        .offset(int(offset))
    )
    rows = conn.execute(stmt).mappings().fetchall()
    return hydrate_units(conn, rows, include_target=include_target)


def search_glossary(
    conn: Connection,
    query: str,
    *,
    scope: str | None = None,
    category: str | None = None,
    limit: int = 25,
) -> list[GlossaryTerm]:
    """Search glossary terms across source_term, aliases, target_term, and usage_notes."""
    match_clauses = _build_match_clauses(
        table=glossary_terms,
        columns=[
            glossary_terms.c.source_term,
            glossary_terms.c.aliases_text,
            glossary_terms.c.target_term,
            glossary_terms.c.usage_notes,
        ],
        word_fts_table="glossary_fts_word",
        trigram_fts_table="glossary_fts_trigram",
        query=query,
    )
    stmt = select(glossary_terms).where(*match_clauses)
    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        stmt = stmt.where(
            or_(glossary_terms.c.scope_id == scope_id, glossary_terms.c.scope_id.is_(None))
        )
    if category is not None:
        stmt = stmt.where(glossary_terms.c.category == category)

    rows = conn.execute(
        stmt.order_by(glossary_terms.c.source_term.asc()).limit(int(limit))
    ).mappings().fetchall()
    return [row_to_term(r) for r in rows]


def search_summaries(
    conn: Connection,
    query: str,
    *,
    scope: str | None = None,
    kind: str | None = None,
    limit: int = 25,
) -> list[Summary]:
    """Search summaries across title and content."""
    match_clauses = _build_match_clauses(
        table=summaries,
        columns=[summaries.c.title, summaries.c.content],
        word_fts_table="summaries_fts_word",
        trigram_fts_table="summaries_fts_trigram",
        query=query,
    )
    stmt = select(summaries).where(*match_clauses)
    if scope is not None:
        stmt = stmt.where(summaries.c.scope_id == resolve_scope_id(conn, scope))
    if kind is not None:
        stmt = stmt.where(summaries.c.kind == kind)

    rows = conn.execute(
        stmt.order_by(summaries.c.updated_at.desc(), summaries.c.id.asc()).limit(int(limit))
    ).mappings().fetchall()
    return [row_to_summary(r) for r in rows]


def pack_vector(vec: list[float]) -> bytes:
    """Serialize float vector into compact little-endian float32 bytes."""
    arr = array("f", [float(x) for x in vec])
    return arr.tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    """Deserialize float32 bytes into a Python float list."""
    arr = array("f")
    arr.frombytes(blob)
    return list(arr)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length float vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def index_embeddings(
    conn: Connection,
    provider: EmbeddingProvider,
    *,
    entity_type: str = "unit",
    field: str = "source_text",
    scope: str | None = None,
) -> int:
    """Compute and store embeddings for units, summaries, or glossary terms."""
    if entity_type == "unit":
        if field not in ("source_text", "target_text", "notes"):
            raise ValidationError(f"Unsupported unit embedding field: {field!r}")
        col = units.c[field]
        stmt = select(units.c.id, col.label("txt")).where(col != "")
        if scope is not None:
            stmt = stmt.where(units.c.scope_id == resolve_scope_id(conn, scope))
    elif entity_type == "summary":
        if field not in ("content", "title"):
            raise ValidationError(f"Unsupported summary embedding field: {field!r}")
        col = summaries.c[field]
        stmt = select(summaries.c.id, col.label("txt")).where(col != "")
    elif entity_type == "glossary":
        if field not in ("source_term", "target_term", "usage_notes"):
            raise ValidationError(f"Unsupported glossary embedding field: {field!r}")
        col = glossary_terms.c[field]
        stmt = select(glossary_terms.c.id, col.label("txt")).where(col != "")
    else:
        raise ValidationError(f"Unsupported entity_type for embeddings: {entity_type!r}")

    rows = conn.execute(stmt).mappings().fetchall()
    items = [(str(r["id"]), str(r["txt"])) for r in rows if str(r["txt"]).strip()]
    if not items:
        return 0

    vectors = provider.embed([txt for _, txt in items])
    if len(vectors) != len(items):
        raise ValidationError(
            f"EmbeddingProvider returned {len(vectors)} vectors for {len(items)} texts"
        )

    now = utc_now()
    with transaction(conn):
        for (eid, _), vec in zip(items, vectors):
            up_stmt = sqlite_insert(embeddings).values(
                entity_type=entity_type,
                entity_id=eid,
                chunk_field=field,
                model=provider.model_name,
                dims=len(vec),
                vector_blob=pack_vector(vec),
                updated_at=now,
            )
            up_stmt = up_stmt.on_conflict_do_update(
                index_elements=[
                    embeddings.c.entity_type,
                    embeddings.c.entity_id,
                    embeddings.c.chunk_field,
                    embeddings.c.model,
                ],
                set_={
                    "dims": up_stmt.excluded.dims,
                    "vector_blob": up_stmt.excluded.vector_blob,
                    "updated_at": up_stmt.excluded.updated_at,
                },
            )
            conn.execute(up_stmt)
    return len(items)


def search_semantic(
    conn: Connection,
    query: str,
    *,
    provider: EmbeddingProvider | None = None,
    entity_type: str = "unit",
    field: str = "source_text",
    limit: int = 10,
    include_target: bool = True,
) -> list[dict[str, Any]]:
    """Run vector similarity search using the supplied EmbeddingProvider."""
    if provider is None:
        raise ValidationError(
            "No EmbeddingProvider configured; configure a semantic embedding provider to use search_semantic."
        )
    if not query.strip():
        raise ValidationError("Search query must be non-empty")

    if entity_type == "unit" and not include_target and field in ("target_text", "notes"):
        field = "source_text"

    q_vecs = provider.embed([query])
    if not q_vecs:
        return []
    q_vec = q_vecs[0]

    rows = conn.execute(
        select(embeddings.c.entity_id, embeddings.c.vector_blob).where(
            embeddings.c.entity_type == entity_type,
            embeddings.c.chunk_field == field,
            embeddings.c.model == provider.model_name,
        )
    ).mappings().fetchall()

    scored: list[tuple[float, str]] = []
    for r in rows:
        vec = unpack_vector(bytes(r["vector_blob"]))
        score = cosine_similarity(q_vec, vec)
        scored.append((score, str(r["entity_id"])))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top = scored[: int(limit)]
    if not top:
        return []

    ids = [eid for _, eid in top]
    if entity_type == "unit":
        u_rows = conn.execute(select(units).where(units.c.id.in_(ids))).mappings().fetchall()
        by_id: dict[str, Any] = {
            u.id: u for u in hydrate_units(conn, u_rows, include_target=include_target)
        }
    elif entity_type == "summary":
        s_rows = conn.execute(
            select(summaries).where(summaries.c.id.in_(ids))
        ).mappings().fetchall()
        by_id = {str(r["id"]): row_to_summary(r) for r in s_rows}
    elif entity_type == "glossary":
        g_rows = conn.execute(
            select(glossary_terms).where(glossary_terms.c.id.in_(ids))
        ).mappings().fetchall()
        by_id = {str(r["id"]): row_to_term(r) for r in g_rows}
    else:
        raise ValidationError(f"Unsupported entity_type: {entity_type!r}")

    return [
        {"score": score, "item": by_id[eid]}
        for score, eid in top
        if eid in by_id
    ]
