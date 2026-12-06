"""Hybrid search (dual FTS5 + CJK short-token fallback) and extensible semantic retrieval."""

from __future__ import annotations

import math
import re
import sqlite3
from array import array
from typing import Any, Protocol, runtime_checkable

from sarcinator.db import transaction
from sarcinator.errors import ValidationError
from sarcinator.models import GlossaryTerm, Summary, Unit
from sarcinator.services._shared import resolve_scope_id, utc_now
from sarcinator.services.glossary import _row_to_term
from sarcinator.services.memory import _row_to_summary
from sarcinator.services.units import _build_unit_filters, hydrate_units

_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")

_UNIT_FIELD_MAP = {
    "source": "source_text",
    "source_text": "source_text",
    "target": "target_text",
    "target_text": "target_text",
    "notes": "notes",
}


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol for pluggable local or API-based text embedding providers."""

    model_name: str

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one float embedding vector per input text."""
        ...


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _has_cjk(text: str) -> bool:
    return bool(_CJK_CHAR_RE.search(text))


def _build_match_clauses(
    *,
    alias: str,
    columns: list[str],
    word_fts_table: str,
    trigram_fts_table: str,
    query: str,
) -> tuple[list[str], list[Any]]:
    """
    Build SQL WHERE clauses combining FTS5 (unicode61 + trigram) and LIKE fallback.

    - CJK tokens >= 3 chars use the trigram FTS5 index.
    - CJK tokens < 3 chars (where SQLite trigram cannot match) fall back to LIKE.
    - Latin/ASCII tokens >= 1 alnum char use unicode61 FTS5 (with LIKE for pure punctuation).
    """
    clean_query = query.strip()
    if not clean_query:
        raise ValidationError("Search query must be non-empty")

    col_filter = "{" + " ".join(columns) + "} : "
    clauses: list[str] = []
    params: list[Any] = []

    tokens = [t for t in clean_query.split() if t]
    for tok in tokens:
        if _has_cjk(tok):
            if len(tok) >= 3:
                clauses.append(
                    f"{alias}.rowid IN (SELECT rowid FROM {trigram_fts_table} WHERE {trigram_fts_table} MATCH ?)"
                )
                params.append(col_filter + _fts_quote(tok))
            else:
                like_pattern = f"%{_escape_like(tok)}%"
                or_parts = [f"{alias}.{c} LIKE ? ESCAPE '\\'" for c in columns]
                clauses.append("(" + " OR ".join(or_parts) + ")")
                params.extend([like_pattern] * len(columns))
        else:
            has_alnum = any(ch.isalnum() for ch in tok)
            if has_alnum:
                clauses.append(
                    f"{alias}.rowid IN (SELECT rowid FROM {word_fts_table} WHERE {word_fts_table} MATCH ?)"
                )
                params.append(col_filter + _fts_quote(tok))
            else:
                like_pattern = f"%{_escape_like(tok)}%"
                or_parts = [f"{alias}.{c} LIKE ? ESCAPE '\\'" for c in columns]
                clauses.append("(" + " OR ".join(or_parts) + ")")
                params.extend([like_pattern] * len(columns))

    return clauses, params


def search_units(
    conn: sqlite3.Connection,
    query: str,
    *,
    fields: tuple[str, ...] | list[str] = ("source", "target", "notes"),
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    include_target: bool = True,
    limit: int = 25,
) -> list[Unit]:
    """Search translation units across source, target, and/or notes with optional filters."""
    resolved_cols: list[str] = []
    for f in fields:
        col = _UNIT_FIELD_MAP.get(f)
        if col is None:
            raise ValidationError(f"Unsupported unit search field: {f!r}")
        if not include_target and col in ("target_text", "notes"):
            continue
        if col not in resolved_cols:
            resolved_cols.append(col)

    if not resolved_cols:
        resolved_cols = ["source_text"]

    match_clauses, match_params = _build_match_clauses(
        alias="u",
        columns=resolved_cols,
        word_fts_table="units_fts_word",
        trigram_fts_table="units_fts_trigram",
        query=query,
    )
    filter_clauses, filter_params = _build_unit_filters(
        conn,
        scope=scope,
        flag=flag,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
    )

    all_clauses = [*match_clauses, *filter_clauses]
    all_params = [*match_params, *filter_params, int(limit)]
    where_sql = " AND ".join(all_clauses)

    rows = conn.execute(
        f"""
        SELECT u.*
        FROM units u
        JOIN scopes s ON s.id = u.scope_id
        WHERE {where_sql}
        ORDER BY s.seq ASC, u.seq ASC, u.id ASC
        LIMIT ?
        """,
        all_params,
    ).fetchall()
    return hydrate_units(conn, rows, include_target=include_target)


def search_glossary(
    conn: sqlite3.Connection,
    query: str,
    *,
    scope: str | None = None,
    category: str | None = None,
    limit: int = 25,
) -> list[GlossaryTerm]:
    """Search glossary terms across source_term, aliases, target_term, and usage_notes."""
    match_clauses, match_params = _build_match_clauses(
        alias="g",
        columns=["source_term", "aliases_text", "target_term", "usage_notes"],
        word_fts_table="glossary_fts_word",
        trigram_fts_table="glossary_fts_trigram",
        query=query,
    )
    clauses = list(match_clauses)
    params: list[Any] = list(match_params)

    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        clauses.append("(g.scope_id = ? OR g.scope_id IS NULL)")
        params.append(scope_id)
    if category is not None:
        clauses.append("g.category = ?")
        params.append(category)

    params.append(int(limit))
    rows = conn.execute(
        f"""
        SELECT g.* FROM glossary_terms g
        WHERE {' AND '.join(clauses)}
        ORDER BY g.source_term ASC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [_row_to_term(r) for r in rows]


def search_summaries(
    conn: sqlite3.Connection,
    query: str,
    *,
    scope: str | None = None,
    kind: str | None = None,
    limit: int = 25,
) -> list[Summary]:
    """Search summaries across title and content."""
    match_clauses, match_params = _build_match_clauses(
        alias="sm",
        columns=["title", "content"],
        word_fts_table="summaries_fts_word",
        trigram_fts_table="summaries_fts_trigram",
        query=query,
    )
    clauses = list(match_clauses)
    params: list[Any] = list(match_params)

    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        clauses.append("sm.scope_id = ?")
        params.append(scope_id)
    if kind is not None:
        clauses.append("sm.kind = ?")
        params.append(kind)

    params.append(int(limit))
    rows = conn.execute(
        f"""
        SELECT sm.* FROM summaries sm
        WHERE {' AND '.join(clauses)}
        ORDER BY sm.updated_at DESC, sm.id ASC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [_row_to_summary(r) for r in rows]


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
    conn: sqlite3.Connection,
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
        if scope is not None:
            scope_id = resolve_scope_id(conn, scope)
            rows = conn.execute(
                f"SELECT id, {field} AS txt FROM units WHERE scope_id = ? AND {field} != ''",
                (scope_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT id, {field} AS txt FROM units WHERE {field} != ''"
            ).fetchall()
    elif entity_type == "summary":
        if field not in ("content", "title"):
            raise ValidationError(f"Unsupported summary embedding field: {field!r}")
        rows = conn.execute(
            f"SELECT id, {field} AS txt FROM summaries WHERE {field} != ''"
        ).fetchall()
    elif entity_type == "glossary":
        if field not in ("source_term", "target_term", "usage_notes"):
            raise ValidationError(f"Unsupported glossary embedding field: {field!r}")
        rows = conn.execute(
            f"SELECT id, {field} AS txt FROM glossary_terms WHERE {field} != ''"
        ).fetchall()
    else:
        raise ValidationError(f"Unsupported entity_type for embeddings: {entity_type!r}")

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
            conn.execute(
                """
                INSERT INTO embeddings (entity_type, entity_id, chunk_field, model, dims, vector_blob, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entity_type, entity_id, chunk_field, model) DO UPDATE SET
                    dims = excluded.dims,
                    vector_blob = excluded.vector_blob,
                    updated_at = excluded.updated_at
                """,
                (entity_type, eid, field, provider.model_name, len(vec), pack_vector(vec), now),
            )
    return len(items)


def search_semantic(
    conn: sqlite3.Connection,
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
        """
        SELECT entity_id, vector_blob FROM embeddings
        WHERE entity_type = ? AND chunk_field = ? AND model = ?
        """,
        (entity_type, field, provider.model_name),
    ).fetchall()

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
    placeholders = ", ".join("?" for _ in ids)
    if entity_type == "unit":
        u_rows = conn.execute(
            f"SELECT * FROM units WHERE id IN ({placeholders})", ids
        ).fetchall()
        by_id: dict[str, Any] = {
            u.id: u for u in hydrate_units(conn, u_rows, include_target=include_target)
        }
    elif entity_type == "summary":
        s_rows = conn.execute(
            f"SELECT * FROM summaries WHERE id IN ({placeholders})", ids
        ).fetchall()
        by_id = {str(r["id"]): _row_to_summary(r) for r in s_rows}
    elif entity_type == "glossary":
        g_rows = conn.execute(
            f"SELECT * FROM glossary_terms WHERE id IN ({placeholders})", ids
        ).fetchall()
        by_id = {str(r["id"]): _row_to_term(r) for r in g_rows}
    else:
        raise ValidationError(f"Unsupported entity_type: {entity_type!r}")

    return [
        {"score": score, "item": by_id[eid]}
        for score, eid in top
        if eid in by_id
    ]
