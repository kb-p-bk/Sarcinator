"""Glossary / termbase service and CJK-safe longest-match term scanner."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import Connection, and_, case, insert, or_, select, update

from sarcinator.db import transaction
from sarcinator.db.tables import glossary_terms
from sarcinator.errors import NotFoundError, PermissionDeniedError, ValidationError
from sarcinator.models import Entity, GlossaryTerm
from sarcinator.services._shared import (
    TERM_BATCH_ALLOWED_KEYS,
    TERM_BATCH_KEY_HINTS,
    resolve_scope_id,
    utc_now,
    validate_batch_item_keys,
)
from sarcinator.services.memory import list_entities
from sarcinator.services.units import get_unit_window

_CJK_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def row_to_term(row: Any) -> GlossaryTerm:
    """Convert a glossary_terms mapping row into a GlossaryTerm model."""
    return GlossaryTerm(
        id=str(row["id"]),
        source_term=str(row["source_term"]),
        aliases=json.loads(str(row["aliases_json"])),
        target_term=str(row["target_term"]),
        category=str(row["category"]),
        usage_notes=str(row["usage_notes"]),
        case_sensitive=bool(row["case_sensitive"]),
        locked=bool(row["locked"]),
        scope_id=row["scope_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _put_term_tx(
    conn: Connection,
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
    now: str | None = None,
) -> str:
    clean_source = source_term.strip()
    if not clean_source:
        raise ValidationError("source_term must be non-empty")
    ts = now or utc_now()

    scope_id = resolve_scope_id(conn, scope)
    if term_id:
        tid = str(term_id).strip()
        existing = conn.execute(
            select(glossary_terms).where(glossary_terms.c.id == tid)
        ).mappings().fetchone()
    else:
        scope_cond = (
            glossary_terms.c.scope_id.is_(None)
            if scope_id is None
            else glossary_terms.c.scope_id == scope_id
        )
        existing = conn.execute(
            select(glossary_terms).where(
                glossary_terms.c.source_term == clean_source, scope_cond
            )
        ).mappings().fetchone()
        tid = str(existing["id"]) if existing is not None else f"trm_{uuid.uuid4().hex[:12]}"

    if existing is not None and bool(existing["locked"]) and not force_locked:
        raise PermissionDeniedError(
            f"Glossary term {clean_source!r} ({tid}) is locked; cannot modify without lock privileges"
        )

    clean_aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
    if existing is not None and aliases is None:
        clean_aliases = json.loads(str(existing["aliases_json"]))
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
            insert(glossary_terms).values(
                id=tid,
                source_term=clean_source,
                aliases_json=json.dumps(clean_aliases, ensure_ascii=False),
                aliases_text=aliases_text,
                target_term=final_target,
                category=category.strip() or "general",
                usage_notes=final_notes,
                case_sensitive=1 if case_sensitive else 0,
                locked=1 if locked else 0,
                scope_id=scope_id,
                created_at=ts,
                updated_at=ts,
            )
        )
    else:
        conn.execute(
            update(glossary_terms)
            .where(glossary_terms.c.id == tid)
            .values(
                source_term=clean_source,
                aliases_json=json.dumps(clean_aliases, ensure_ascii=False),
                aliases_text=aliases_text,
                target_term=final_target,
                category=category.strip() or str(existing["category"]),
                usage_notes=final_notes,
                case_sensitive=1 if case_sensitive else 0,
                locked=1 if locked else 0,
                scope_id=scope_id,
                updated_at=ts,
            )
        )
    return tid


def put_term(
    conn: Connection,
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
    with transaction(conn):
        tid = _put_term_tx(
            conn,
            source_term=source_term,
            target_term=target_term,
            aliases=aliases,
            category=category,
            usage_notes=usage_notes,
            case_sensitive=case_sensitive,
            locked=locked,
            scope=scope,
            term_id=term_id,
            force_locked=force_locked,
        )
    return get_term(conn, tid)


def put_terms_batch(
    conn: Connection,
    terms: list[dict[str, Any]],
    *,
    force_locked: bool = False,
) -> list[GlossaryTerm]:
    """Atomically create or update multiple glossary terms inside a single transaction."""
    if not isinstance(terms, list) or not terms:
        raise ValidationError("terms must be a non-empty list of glossary term objects")

    now = utc_now()
    touched_ids: list[str] = []
    with transaction(conn):
        for idx, item in enumerate(terms):
            validate_batch_item_keys(
                item,
                idx,
                allowed_keys=TERM_BATCH_ALLOWED_KEYS,
                required_keys=("source_term",),
                key_hints=TERM_BATCH_KEY_HINTS,
                label="Batch term item",
            )
            tid = _put_term_tx(
                conn,
                source_term=str(item["source_term"]),
                target_term=str(item.get("target_term") or ""),
                aliases=item.get("aliases"),
                category=str(item.get("category") or "general"),
                usage_notes=str(item.get("usage_notes") or ""),
                case_sensitive=bool(item.get("case_sensitive", False)),
                locked=bool(item.get("locked", False)),
                scope=item.get("scope"),
                term_id=item.get("term_id"),
                force_locked=force_locked,
                now=now,
            )
            if tid not in touched_ids:
                touched_ids.append(tid)

    rows = (
        conn.execute(select(glossary_terms).where(glossary_terms.c.id.in_(touched_ids)))
        .mappings()
        .fetchall()
    )
    by_id = {row["id"]: row_to_term(row) for row in rows}
    return [by_id[tid] for tid in touched_ids if tid in by_id]


def get_term(
    conn: Connection,
    term_id_or_source: str,
    *,
    scope: str | None = None,
) -> GlossaryTerm:
    """Fetch a glossary term by ID or source_term (preferring scope match over global)."""
    scope_id = resolve_scope_id(conn, scope)
    if scope_id is not None:
        stmt = (
            select(glossary_terms)
            .where(
                or_(
                    glossary_terms.c.id == term_id_or_source,
                    and_(
                        glossary_terms.c.source_term == term_id_or_source,
                        or_(
                            glossary_terms.c.scope_id == scope_id,
                            glossary_terms.c.scope_id.is_(None),
                        ),
                    ),
                )
            )
            .order_by(case((glossary_terms.c.scope_id == scope_id, 0), else_=1))
            .limit(1)
        )
    else:
        stmt = (
            select(glossary_terms)
            .where(
                or_(
                    glossary_terms.c.id == term_id_or_source,
                    glossary_terms.c.source_term == term_id_or_source,
                )
            )
            .order_by(case((glossary_terms.c.scope_id.is_(None), 0), else_=1))
            .limit(1)
        )

    row = conn.execute(stmt).mappings().fetchone()
    if row is None:
        raise NotFoundError(f"Glossary term not found: {term_id_or_source!r}")
    return row_to_term(row)


def list_terms(
    conn: Connection,
    *,
    category: str | None = None,
    scope: str | None = None,
    locked: bool | None = None,
    include_global_with_scope: bool = True,
    limit: int = 500,
) -> list[GlossaryTerm]:
    """List glossary terms with optional category, scope, and lock filters."""
    stmt = select(glossary_terms)
    if category is not None:
        stmt = stmt.where(glossary_terms.c.category == category)
    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        if include_global_with_scope:
            stmt = stmt.where(
                or_(
                    glossary_terms.c.scope_id == scope_id,
                    glossary_terms.c.scope_id.is_(None),
                )
            )
        else:
            stmt = stmt.where(glossary_terms.c.scope_id == scope_id)
    if locked is not None:
        stmt = stmt.where(glossary_terms.c.locked == (1 if locked else 0))

    rows = conn.execute(
        stmt.order_by(glossary_terms.c.source_term.asc()).limit(int(limit))
    ).mappings().fetchall()
    return [row_to_term(r) for r in rows]


def lock_term(
    conn: Connection,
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
            update(glossary_terms)
            .where(glossary_terms.c.id == term.id)
            .values(locked=1 if locked else 0, updated_at=now)
        )
    return get_term(conn, term.id)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _find_spans(haystack: str, needle: str, *, case_sensitive: bool) -> list[tuple[int, int]]:
    """
    Find match spans (start, end) for a glossary surface form in haystack.

    Supports:
    - `re:<pattern>` for explicit regex matching
    - `*` wildcards inside non-CJK terms (e.g. `consul*`, `re* public*`) for inflectional stems
    - Unicode word boundaries (`(?<!\\w)...(?!\\w)`) for Latin/spaced scripts (including diacritics)
    - Unspaced substring matching for CJK scripts
    """
    if not needle:
        return []
    flags = 0 if case_sensitive else re.IGNORECASE

    if needle.startswith("re:"):
        raw_pattern = needle[3:]
        if not raw_pattern:
            return []
        try:
            compiled = re.compile(raw_pattern, flags=flags)
        except re.error as exc:
            raise ValidationError(f"Invalid glossary regex {needle!r}: {exc}") from exc
        return [(m.start(), m.end()) for m in compiled.finditer(haystack) if m.end() > m.start()]

    is_cjk = bool(_CJK_SCRIPT_RE.search(needle))

    if "*" in needle and not is_cjk:
        parts = [re.escape(part) for part in needle.split("*")]
        core = r"\w*".join(parts)
        prefix = r"(?<!\w)" if (needle[0] == "*" or _is_word_char(needle[0])) else ""
        suffix = r"(?!\w)" if (needle[-1] == "*" or _is_word_char(needle[-1])) else ""
        pattern = f"{prefix}{core}{suffix}"
        return [
            (m.start(), m.end())
            for m in re.finditer(pattern, haystack, flags=flags)
            if m.end() > m.start()
        ]

    if not is_cjk and any(ch.isalnum() for ch in needle):
        prefix = r"(?<!\w)" if _is_word_char(needle[0]) else ""
        suffix = r"(?!\w)" if _is_word_char(needle[-1]) else ""
        pattern = f"{prefix}{re.escape(needle)}{suffix}"
        return [(m.start(), m.end()) for m in re.finditer(pattern, haystack, flags=flags)]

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
    """Scan haystack greedily preferring the longest matched text spans."""
    raw_matches: list[tuple[int, int, str, str, Any]] = []
    for item_id, surface, case_sens, payload in candidates:
        for s, e in _find_spans(haystack, surface, case_sensitive=case_sens):
            raw_matches.append((s, e, item_id, haystack[s:e], payload))

    raw_matches.sort(key=lambda m: (-(m[1] - m[0]), m[0]))
    occupied: list[tuple[int, int]] = []
    hits_by_id: dict[str, dict[str, Any]] = {}

    def _overlaps(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e in occupied)

    for s, e, item_id, matched_text, payload in raw_matches:
        if _overlaps(s, e):
            continue
        occupied.append((s, e))
        bucket = hits_by_id.get(item_id)
        if bucket is None:
            hits_by_id[item_id] = {
                "item": payload,
                "matched_forms": [matched_text],
                "count": 1,
            }
        else:
            if matched_text not in bucket["matched_forms"]:
                bucket["matched_forms"].append(matched_text)
            bucket["count"] += 1

    return sorted(hits_by_id.values(), key=lambda h: (-h["count"], h["matched_forms"][0]))


def scan_terms(
    conn: Connection,
    *,
    text: str | None = None,
    unit_id: str | None = None,
    before: int = 0,
    after: int = 0,
    scope: str | None = None,
    include_entities: bool = True,
) -> dict[str, Any]:
    """Scan raw text or a unit/window for matching glossary terms and entities."""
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
    term_candidates: list[tuple[str, str, bool, GlossaryTerm]] = []
    for t in terms:
        for form in (t.source_term, *t.aliases):
            if form:
                term_candidates.append((t.id, form, t.case_sensitive, t))

    term_hits = _longest_match_scan(haystack, term_candidates)

    entity_hits: list[dict[str, Any]] = []
    if include_entities:
        entities_list = list_entities(conn, limit=10_000)
        ent_candidates: list[tuple[str, str, bool, Entity]] = []
        for ent in entities_list:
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
