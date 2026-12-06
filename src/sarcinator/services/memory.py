"""Scoped narrative summaries and entity/character memory services."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from sarcinator.db import transaction
from sarcinator.errors import NotFoundError, ValidationError
from sarcinator.models import Entity, EntityState, Summary
from sarcinator.services._shared import resolve_scope_id, utc_now


def _validate_unit_ref(conn: sqlite3.Connection, unit_id: str | None) -> str | None:
    if unit_id is None:
        return None
    clean = str(unit_id).strip()
    if not clean:
        return None
    row = conn.execute("SELECT id FROM units WHERE id = ?", (clean,)).fetchone()
    if row is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")
    return str(row["id"])


def _row_to_summary(row: sqlite3.Row) -> Summary:
    return Summary(
        id=str(row["id"]),
        scope_id=row["scope_id"],
        start_unit_id=row["start_unit_id"],
        end_unit_id=row["end_unit_id"],
        kind=str(row["kind"]),
        title=str(row["title"]),
        content=str(row["content"]),
        updated_by=str(row["updated_by"]),
        updated_role=str(row["updated_role"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def put_summary(
    conn: sqlite3.Connection,
    *,
    content: str,
    kind: str = "recap",
    title: str = "",
    summary_id: str | None = None,
    scope: str | None = None,
    start_unit_id: str | None = None,
    end_unit_id: str | None = None,
    agent_id: str = "user",
    role: str = "admin",
) -> Summary:
    """Create or update a summary (works with or without scopes/units)."""
    if not isinstance(content, str) or not content.strip():
        raise ValidationError("Summary content must be non-empty")
    clean_kind = str(kind).strip() or "recap"
    now = utc_now()

    with transaction(conn):
        scope_id = resolve_scope_id(conn, scope)
        s_uid = _validate_unit_ref(conn, start_unit_id)
        e_uid = _validate_unit_ref(conn, end_unit_id)
        sid = str(summary_id).strip() if summary_id else f"sum_{uuid.uuid4().hex[:12]}"

        existing = conn.execute("SELECT id FROM summaries WHERE id = ?", (sid,)).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO summaries (
                    id, scope_id, start_unit_id, end_unit_id, kind, title, content,
                    updated_by, updated_role, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    scope_id,
                    s_uid,
                    e_uid,
                    clean_kind,
                    title.strip(),
                    content,
                    agent_id,
                    role,
                    now,
                    now,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE summaries
                SET scope_id = ?, start_unit_id = ?, end_unit_id = ?, kind = ?,
                    title = ?, content = ?, updated_by = ?, updated_role = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    scope_id,
                    s_uid,
                    e_uid,
                    clean_kind,
                    title.strip(),
                    content,
                    agent_id,
                    role,
                    now,
                    sid,
                ),
            )

    return get_summary(conn, sid)


def get_summary(conn: sqlite3.Connection, summary_id: str) -> Summary:
    """Fetch a summary by ID."""
    row = conn.execute("SELECT * FROM summaries WHERE id = ?", (summary_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Summary not found: {summary_id!r}")
    return _row_to_summary(row)


def list_summaries(
    conn: sqlite3.Connection,
    *,
    scope: str | None = None,
    kind: str | None = None,
    limit: int = 100,
) -> list[Summary]:
    """List summaries filtered by optional scope and kind."""
    clauses: list[str] = []
    params: list[Any] = []
    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        clauses.append("scope_id = ?")
        params.append(scope_id)
    if kind is not None:
        clauses.append("kind = ?")
        params.append(kind)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    rows = conn.execute(
        f"SELECT * FROM summaries {where_sql} ORDER BY updated_at DESC, id ASC LIMIT ?",
        params,
    ).fetchall()
    return [_row_to_summary(r) for r in rows]


def delete_summary(conn: sqlite3.Connection, summary_id: str) -> None:
    """Delete a summary by ID."""
    with transaction(conn):
        cur = conn.execute("DELETE FROM summaries WHERE id = ?", (summary_id,))
        if cur.rowcount == 0:
            raise NotFoundError(f"Summary not found: {summary_id!r}")


def _row_to_entity(row: sqlite3.Row) -> Entity:
    return Entity(
        id=str(row["id"]),
        canonical_name=str(row["canonical_name"]),
        target_name=str(row["target_name"]),
        kind=str(row["kind"]),
        aliases=json.loads(row["aliases_json"]),
        voice_notes=str(row["voice_notes"]),
        traits=json.loads(row["traits_json"]),
        first_seen_unit_id=row["first_seen_unit_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def put_entity(
    conn: sqlite3.Connection,
    *,
    canonical_name: str,
    target_name: str = "",
    kind: str = "character",
    aliases: list[str] | None = None,
    voice_notes: str = "",
    traits: dict[str, Any] | None = None,
    first_seen_unit_id: str | None = None,
    entity_id: str | None = None,
) -> Entity:
    """Create or update an entity profile (character, location, faction, item, etc.)."""
    clean_name = canonical_name.strip()
    if not clean_name:
        raise ValidationError("canonical_name must be non-empty")
    clean_kind = kind.strip() or "character"
    now = utc_now()

    with transaction(conn):
        first_uid = _validate_unit_ref(conn, first_seen_unit_id)
        if entity_id:
            eid = str(entity_id).strip()
            existing = conn.execute("SELECT * FROM entities WHERE id = ?", (eid,)).fetchone()
        else:
            existing = conn.execute(
                "SELECT * FROM entities WHERE canonical_name = ? AND kind = ?",
                (clean_name, clean_kind),
            ).fetchone()
            eid = str(existing["id"]) if existing is not None else f"ent_{uuid.uuid4().hex[:12]}"

        clean_aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
        traits_dict = dict(traits or {})

        if existing is None:
            conn.execute(
                """
                INSERT INTO entities (
                    id, canonical_name, target_name, kind, aliases_json, voice_notes,
                    traits_json, first_seen_unit_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    clean_name,
                    target_name.strip(),
                    clean_kind,
                    json.dumps(clean_aliases, ensure_ascii=False),
                    voice_notes,
                    json.dumps(traits_dict, ensure_ascii=False),
                    first_uid,
                    now,
                    now,
                ),
            )
        else:
            merged_traits = {**json.loads(existing["traits_json"]), **traits_dict}
            final_aliases = (
                clean_aliases if aliases is not None else json.loads(existing["aliases_json"])
            )
            final_target = target_name.strip() if target_name else str(existing["target_name"])
            final_voice = voice_notes if voice_notes else str(existing["voice_notes"])
            final_first = first_uid if first_uid is not None else existing["first_seen_unit_id"]
            conn.execute(
                """
                UPDATE entities
                SET canonical_name = ?, target_name = ?, kind = ?, aliases_json = ?,
                    voice_notes = ?, traits_json = ?, first_seen_unit_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    clean_name,
                    final_target,
                    clean_kind,
                    json.dumps(final_aliases, ensure_ascii=False),
                    final_voice,
                    json.dumps(merged_traits, ensure_ascii=False),
                    final_first,
                    now,
                    eid,
                ),
            )

    return get_entity(conn, eid)


def get_entity(conn: sqlite3.Connection, entity_id_or_name: str) -> Entity:
    """Fetch an entity by ID or canonical_name."""
    row = conn.execute(
        "SELECT * FROM entities WHERE id = ? OR canonical_name = ? LIMIT 1",
        (entity_id_or_name, entity_id_or_name),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Entity not found: {entity_id_or_name!r}")
    return _row_to_entity(row)


def list_entities(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
    limit: int = 200,
) -> list[Entity]:
    """List entities optionally filtered by kind."""
    if kind is not None:
        rows = conn.execute(
            "SELECT * FROM entities WHERE kind = ? ORDER BY canonical_name ASC LIMIT ?",
            (kind, int(limit)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM entities ORDER BY kind ASC, canonical_name ASC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [_row_to_entity(r) for r in rows]


def add_entity_state(
    conn: sqlite3.Connection,
    entity_id_or_name: str,
    *,
    state_notes: str,
    traits: dict[str, Any] | None = None,
    scope: str | None = None,
    start_unit_id: str | None = None,
    end_unit_id: str | None = None,
) -> EntityState:
    """Attach a scope- or range-specific state evolution note to an entity."""
    if not state_notes.strip():
        raise ValidationError("state_notes must be non-empty")
    entity = get_entity(conn, entity_id_or_name)
    now = utc_now()
    with transaction(conn):
        scope_id = resolve_scope_id(conn, scope)
        s_uid = _validate_unit_ref(conn, start_unit_id)
        e_uid = _validate_unit_ref(conn, end_unit_id)
        cur = conn.execute(
            """
            INSERT INTO entity_states (
                entity_id, scope_id, start_unit_id, end_unit_id, state_notes, traits_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entity.id,
                scope_id,
                s_uid,
                e_uid,
                state_notes,
                json.dumps(dict(traits or {}), ensure_ascii=False),
                now,
            ),
        )
        state_id = int(cur.lastrowid)

    row = conn.execute("SELECT * FROM entity_states WHERE id = ?", (state_id,)).fetchone()
    return EntityState(
        id=int(row["id"]),
        entity_id=str(row["entity_id"]),
        scope_id=row["scope_id"],
        start_unit_id=row["start_unit_id"],
        end_unit_id=row["end_unit_id"],
        state_notes=str(row["state_notes"]),
        traits=json.loads(row["traits_json"]),
        updated_at=str(row["updated_at"]),
    )


def list_entity_states(conn: sqlite3.Connection, entity_id_or_name: str) -> list[EntityState]:
    """List chronological state notes for an entity."""
    entity = get_entity(conn, entity_id_or_name)
    rows = conn.execute(
        "SELECT * FROM entity_states WHERE entity_id = ? ORDER BY id ASC",
        (entity.id,),
    ).fetchall()
    return [
        EntityState(
            id=int(r["id"]),
            entity_id=str(r["entity_id"]),
            scope_id=r["scope_id"],
            start_unit_id=r["start_unit_id"],
            end_unit_id=r["end_unit_id"],
            state_notes=str(r["state_notes"]),
            traits=json.loads(r["traits_json"]),
            updated_at=str(r["updated_at"]),
        )
        for r in rows
    ]
