"""Glossary / termbase service and CJK-safe longest-match term scanner."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any

from sarcinator.db import transaction
from sarcinator.errors import NotFoundError, PermissionDeniedError, ValidationError
from sarcinator.models import Entity, GlossaryTerm
from sarcinator.services._shared import resolve_scope_id, utc_now
from sarcinator.services.memory import list_entities
from sarcinator.services.units import get_unit_window

_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_ \-'’]*[A-Za-z0-9]$|^[A-Za-z0-9]$")


def _row_to_term(row: sqlite3.Row) -> GlossaryTerm:
    return GlossaryTerm(
        id=str(row["id"]),
        source_term=str(row["source_term"]),
        aliases=json.loads(row["aliases_json"]),
        target_term=str(row["target_term"]),
        category=str(row["category"]),
        usage_notes=str(row["usage_notes"]),
        case_sensitive=bool(row["case_sensitive"]),
        locked=bool(row["locked"]),
        scope_id=row["scope_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def put_term(
    conn: sqlite3.Connection,
    *,
    source_term: str,
    target_term: str = "",
    aliases: list[str] | None = None,
    category: str = "general",
    usage_notes: str = "",
    case_sensitive: bool = False,
    locked: bool = False,
    scope: str | None = None,
    term_id: str | None = None,
    force_locked: bool = False,
) -> GlossaryTerm:
    """Create or update a glossary term, protecting locked entries unless force_locked=True."""
    clean_source = source_term.strip()
    if not clean_source:
        raise ValidationError("source_term must be non-empty")
    now = utc_now()

    with transaction(conn):
        scope_id = resolve_scope_id(conn, scope)
        if term_id:
            tid = str(term_id).strip()
            existing = conn.execute("SELECT * FROM glossary_terms WHERE id = ?", (tid,)).fetchone()
        else:
            if scope_id is None:
                existing = conn.execute(
                    "SELECT * FROM glossary_terms WHERE source_term = ? AND scope_id IS NULL",
                    (clean_source,),
                ).fetchone()
            else:
                existing = conn.execute(
                    "SELECT * FROM glossary_terms WHERE source_term = ? AND scope_id = ?",
                    (clean_source, scope_id),
                ).fetchone()
            tid = str(existing["id"]) if existing is not None else f"trm_{uuid.uuid4().hex[:12]}"

        if existing is not None and bool(existing["locked"]) and not force_locked:
            raise PermissionDeniedError(
                f"Glossary term {clean_source!r} ({tid}) is locked; cannot modify without lock privileges"
            )

        clean_aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
        if existing is not None and aliases is None:
            clean_aliases = json.loads(existing["aliases_json"])
        aliases_text = " | ".join(clean_aliases)

        final_target = (
            target_term.strip()
            if target_term or existing is None
            else str(existing["target_term"])
        )
        final_notes = (
            usage_notes
            if usage_notes or existing is None
            else str(existing["usage_notes"])
        )

        if existing is None:
            conn.execute(
                """
                INSERT INTO glossary_terms (
                    id, source_term, aliases_json, aliases_text, target_term, category,
                    usage_notes, case_sensitive, locked, scope_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    clean_source,
                    json.dumps(clean_aliases, ensure_ascii=False),
                    aliases_text,
                    final_target,
                    category.strip() or "general",
                    final_notes,
                    1 if case_sensitive else 0,
                    1 if locked else 0,
                    scope_id,
                    now,
                    now,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE glossary_terms
                SET source_term = ?, aliases_json = ?, aliases_text = ?, target_term = ?,
                    category = ?, usage_notes = ?, case_sensitive = ?, locked = ?,
                    scope_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    clean_source,
                    json.dumps(clean_aliases, ensure_ascii=False),
                    aliases_text,
                    final_target,
                    category.strip() or str(existing["category"]),
                    final_notes,
                    1 if case_sensitive else 0,
                    1 if locked else 0,
                    scope_id,
                    now,
                    tid,
                ),
            )

    return get_term(conn, tid)


def get_term(
    conn: sqlite3.Connection,
    term_id_or_source: str,
    *,
    scope: str | None = None,
) -> GlossaryTerm:
    """Fetch a glossary term by ID or source_term (preferring scope match over global)."""
    scope_id = resolve_scope_id(conn, scope)
    if scope_id is not None:
        row = conn.execute(
            """
            SELECT * FROM glossary_terms
            WHERE id = ? OR (source_term = ? AND (scope_id = ? OR scope_id IS NULL))
            ORDER BY CASE WHEN scope_id = ? THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (term_id_or_source, term_id_or_source, scope_id, scope_id),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT * FROM glossary_terms
            WHERE id = ? OR source_term = ?
            ORDER BY CASE WHEN scope_id IS NULL THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (term_id_or_source, term_id_or_source),
        ).fetchone()
    if row is None:
        raise NotFoundError(f"Glossary term not found: {term_id_or_source!r}")
    return _row_to_term(row)


def list_terms(
    conn: sqlite3.Connection,
    *,
    category: str | None = None,
    scope: str | None = None,
    locked: bool | None = None,
    include_global_with_scope: bool = True,
    limit: int = 500,
) -> list[GlossaryTerm]:
    """List glossary terms with optional category, scope, and lock filters."""
    clauses: list[str] = []
    params: list[Any] = []
    if category is not None:
        clauses.append("category = ?")
        params.append(category)
    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        if include_global_with_scope:
            clauses.append("(scope_id = ? OR scope_id IS NULL)")
            params.append(scope_id)
        else:
            clauses.append("scope_id = ?")
            params.append(scope_id)
    if locked is not None:
        clauses.append("locked = ?")
        params.append(1 if locked else 0)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    rows = conn.execute(
        f"SELECT * FROM glossary_terms {where_sql} ORDER BY source_term ASC LIMIT ?",
        params,
    ).fetchall()
    return [_row_to_term(r) for r in rows]


def lock_term(
    conn: sqlite3.Connection,
    term_id_or_source: str,
    *,
    locked: bool = True,
    scope: str | None = None,
) -> GlossaryTerm:
    """Lock or unlock a glossary term."""
    term = get_term(conn, term_id_or_source, scope=scope)
    now = utc_now()
    with transaction(conn):
        conn.execute(
            "UPDATE glossary_terms SET locked = ?, updated_at = ? WHERE id = ?",
            (1 if locked else 0, now, term.id),
        )
    return get_term(conn, term.id)


def _find_spans(haystack: str, needle: str, *, case_sensitive: bool) -> list[tuple[int, int]]:
    """Find all match spans (start, end) for needle in haystack (CJK-safe + Latin word-boundary)."""
    if not needle:
        return []
    flags = 0 if case_sensitive else re.IGNORECASE
    if _ASCII_WORD_RE.match(needle):
        pattern = rf"(?<![A-Za-z0-9_]){re.escape(needle)}(?![A-Za-z0-9_])"
        return [(m.start(), m.end()) for m in re.finditer(pattern, haystack, flags=flags)]

    # Non-ASCII / CJK / mixed symbol substring matching
    src = haystack if case_sensitive else haystack.casefold()
    sub = needle if case_sensitive else needle.casefold()
    spans: list[tuple[int, int]] = []
    start = 0
    step = len(sub)
    while True:
        idx = src.find(sub, start)
        if idx == -1:
            break
        spans.append((idx, idx + step))
        start = idx + step
    return spans


def _longest_match_scan(
    haystack: str,
    candidates: list[tuple[str, str, bool, Any]],
) -> list[dict[str, Any]]:
    """
    Scan haystack using longest-first surface matching.

    candidates: list of (item_id, surface_form, case_sensitive, payload_obj)
    """
    # Sort longest surface forms first so e.g. "魔法学院" claims its span before "魔法".
    ordered = sorted(candidates, key=lambda c: len(c[1]), reverse=True)
    occupied: list[tuple[int, int]] = []
    hits_by_id: dict[str, dict[str, Any]] = {}

    def _overlaps(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e in occupied)

    for item_id, surface, case_sens, payload in ordered:
        spans = _find_spans(haystack, surface, case_sensitive=case_sens)
        fresh_spans = [(s, e) for s, e in spans if not _overlaps(s, e)]
        if not fresh_spans:
            continue
        occupied.extend(fresh_spans)
        bucket = hits_by_id.get(item_id)
        if bucket is None:
            hits_by_id[item_id] = {
                "item": payload,
                "matched_forms": [surface],
                "count": len(fresh_spans),
            }
        else:
            if surface not in bucket["matched_forms"]:
                bucket["matched_forms"].append(surface)
            bucket["count"] += len(fresh_spans)

    return sorted(hits_by_id.values(), key=lambda h: (-h["count"], h["matched_forms"][0]))


def scan_terms(
    conn: sqlite3.Connection,
    *,
    text: str | None = None,
    unit_id: str | None = None,
    before: int = 0,
    after: int = 0,
    scope: str | None = None,
    include_entities: bool = True,
) -> dict[str, Any]:
    """
    Scan raw text or a unit/window for matching glossary terms and entities.

    Works with raw text directly (no ingested units required) or via unit_id.
    """
    if text is None and unit_id is None:
        raise ValidationError("Either 'text' or 'unit_id' must be provided to scan_terms")

    active_scope = scope
    if text is not None:
        haystack = text
    else:
        win = get_unit_window(conn, str(unit_id), before=before, after=after, include_target=False)
        all_units = [*win.before, win.center, *win.after]
        haystack = "\n".join(u.source_text for u in all_units)
        if active_scope is None:
            active_scope = win.center.scope_id

    terms = list_terms(conn, scope=active_scope, include_global_with_scope=True, limit=10_000)
    # Prefer scope-specific definitions over global when source_term collides.
    term_candidates: list[tuple[str, str, bool, GlossaryTerm]] = []
    for t in terms:
        for form in (t.source_term, *t.aliases):
            if form:
                term_candidates.append((t.id, form, t.case_sensitive, t))

    term_hits = _longest_match_scan(haystack, term_candidates)

    entity_hits: list[dict[str, Any]] = []
    if include_entities:
        entities = list_entities(conn, limit=10_000)
        ent_candidates: list[tuple[str, str, bool, Entity]] = []
        for ent in entities:
            for form in (ent.canonical_name, *ent.aliases):
                if form:
                    ent_candidates.append((ent.id, form, False, ent))
        entity_hits = _longest_match_scan(haystack, ent_candidates)

    return {
        "text_length": len(haystack),
        "terms": [
            {
                "term": h["item"],
                "matched_forms": h["matched_forms"],
                "count": h["count"],
            }
            for h in term_hits
        ],
        "entities": [
            {
                "entity": h["item"],
                "matched_forms": h["matched_forms"],
                "count": h["count"],
            }
            for h in entity_hits
        ],
    }
