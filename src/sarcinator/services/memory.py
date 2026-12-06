"""Scoped narrative summaries and entity/character memory services."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import Connection, delete, insert, or_, select, update

from sarcinator.db import transaction
from sarcinator.db.tables import entities, entity_states, summaries, units
from sarcinator.errors import NotFoundError, ValidationError
from sarcinator.models import Entity, EntityState, Summary
from sarcinator.services._shared import resolve_scope_id, utc_now


def _validate_unit_ref(conn: Connection, unit_id: str | None) -> str | None:
    if unit_id is None:
        return None
    clean = str(unit_id).strip()
    if not clean:
        return None
    val = conn.execute(select(units.c.id).where(units.c.id == clean)).scalar_one_or_none()
    if val is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")
    return str(val)


def row_to_summary(row: Any) -> Summary:
    """Convert a summaries mapping row into a Summary model."""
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
    conn: Connection,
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

        existing = conn.execute(
            select(summaries.c.id).where(summaries.c.id == sid)
        ).scalar_one_or_none()
        if existing is None:
            conn.execute(
                insert(summaries).values(
                    id=sid,
                    scope_id=scope_id,
                    start_unit_id=s_uid,
                    end_unit_id=e_uid,
                    kind=clean_kind,
                    title=title.strip(),
                    content=content,
                    updated_by=agent_id,
                    updated_role=role,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            conn.execute(
                update(summaries)
                .where(summaries.c.id == sid)
                .values(
                    scope_id=scope_id,
                    start_unit_id=s_uid,
                    end_unit_id=e_uid,
                    kind=clean_kind,
                    title=title.strip(),
                    content=content,
                    updated_by=agent_id,
                    updated_role=role,
                    updated_at=now,
                )
            )

    return get_summary(conn, sid)


def get_summary(conn: Connection, summary_id: str) -> Summary:
    """Fetch a summary by ID."""
    row = conn.execute(select(summaries).where(summaries.c.id == summary_id)).mappings().fetchone()
    if row is None:
        raise NotFoundError(f"Summary not found: {summary_id!r}")
    return row_to_summary(row)


def list_summaries(
    conn: Connection,
    *,
    scope: str | None = None,
    kind: str | None = None,
    include_global: bool = False,
    limit: int = 100,
) -> list[Summary]:
    """List summaries filtered by optional scope (optionally including global) and kind."""
    stmt = select(summaries)
    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        if include_global:
            stmt = stmt.where(
                or_(summaries.c.scope_id == scope_id, summaries.c.scope_id.is_(None))
            )
        else:
            stmt = stmt.where(summaries.c.scope_id == scope_id)
    if kind is not None:
        stmt = stmt.where(summaries.c.kind == kind)
    rows = conn.execute(
        stmt.order_by(summaries.c.updated_at.desc(), summaries.c.id.asc()).limit(int(limit))
    ).mappings().fetchall()
    return [row_to_summary(r) for r in rows]


def delete_summary(conn: Connection, summary_id: str) -> None:
    """Delete a summary by ID."""
    with transaction(conn):
        res = conn.execute(delete(summaries).where(summaries.c.id == summary_id))
        if res.rowcount == 0:
            raise NotFoundError(f"Summary not found: {summary_id!r}")


def _row_to_entity(row: Any) -> Entity:
    return Entity(
        id=str(row["id"]),
        canonical_name=str(row["canonical_name"]),
        target_name=str(row["target_name"]),
        kind=str(row["kind"]),
        aliases=json.loads(str(row["aliases_json"])),
        voice_notes=str(row["voice_notes"]),
        traits=json.loads(str(row["traits_json"])),
        first_seen_unit_id=row["first_seen_unit_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def put_entity(
    conn: Connection,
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
            existing = conn.execute(
                select(entities).where(entities.c.id == eid)
            ).mappings().fetchone()
        else:
            existing = conn.execute(
                select(entities).where(
                    entities.c.canonical_name == clean_name, entities.c.kind == clean_kind
                )
            ).mappings().fetchone()
            eid = str(existing["id"]) if existing is not None else f"ent_{uuid.uuid4().hex[:12]}"

        clean_aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
        traits_dict = dict(traits or {})

        if existing is None:
            conn.execute(
                insert(entities).values(
                    id=eid,
                    canonical_name=clean_name,
                    target_name=target_name.strip(),
                    kind=clean_kind,
                    aliases_json=json.dumps(clean_aliases, ensure_ascii=False),
                    voice_notes=voice_notes,
                    traits_json=json.dumps(traits_dict, ensure_ascii=False),
                    first_seen_unit_id=first_uid,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            merged_traits = {**json.loads(str(existing["traits_json"])), **traits_dict}
            final_aliases = (
                clean_aliases if aliases is not None else json.loads(str(existing["aliases_json"]))
            )
            final_target = target_name.strip() if target_name else str(existing["target_name"])
            final_voice = voice_notes if voice_notes else str(existing["voice_notes"])
            final_first = first_uid if first_uid is not None else existing["first_seen_unit_id"]
            conn.execute(
                update(entities)
                .where(entities.c.id == eid)
                .values(
                    canonical_name=clean_name,
                    target_name=final_target,
                    kind=clean_kind,
                    aliases_json=json.dumps(final_aliases, ensure_ascii=False),
                    voice_notes=final_voice,
                    traits_json=json.dumps(merged_traits, ensure_ascii=False),
                    first_seen_unit_id=final_first,
                    updated_at=now,
                )
            )

    return get_entity(conn, eid)


def get_entity(conn: Connection, entity_id_or_name: str) -> Entity:
    """Fetch an entity by ID or canonical_name."""
    row = conn.execute(
        select(entities)
        .where(
            or_(
                entities.c.id == entity_id_or_name,
                entities.c.canonical_name == entity_id_or_name,
            )
        )
        .limit(1)
    ).mappings().fetchone()
    if row is None:
        raise NotFoundError(f"Entity not found: {entity_id_or_name!r}")
    return _row_to_entity(row)


def list_entities(
    conn: Connection,
    *,
    kind: str | None = None,
    limit: int = 200,
) -> list[Entity]:
    """List entities optionally filtered by kind."""
    stmt = select(entities)
    if kind is not None:
        stmt = stmt.where(entities.c.kind == kind).order_by(entities.c.canonical_name.asc())
    else:
        stmt = stmt.order_by(entities.c.kind.asc(), entities.c.canonical_name.asc())
    rows = conn.execute(stmt.limit(int(limit))).mappings().fetchall()
    return [_row_to_entity(r) for r in rows]


def add_entity_state(
    conn: Connection,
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
        res = conn.execute(
            insert(entity_states).values(
                entity_id=entity.id,
                scope_id=scope_id,
                start_unit_id=s_uid,
                end_unit_id=e_uid,
                state_notes=state_notes,
                traits_json=json.dumps(dict(traits or {}), ensure_ascii=False),
                updated_at=now,
            )
        )
        state_id = int(res.inserted_primary_key[0])

    row = conn.execute(
        select(entity_states).where(entity_states.c.id == state_id)
    ).mappings().fetchone()
    return EntityState(
        id=int(row["id"]),
        entity_id=str(row["entity_id"]),
        scope_id=row["scope_id"],
        start_unit_id=row["start_unit_id"],
        end_unit_id=row["end_unit_id"],
        state_notes=str(row["state_notes"]),
        traits=json.loads(str(row["traits_json"])),
        updated_at=str(row["updated_at"]),
    )


def list_entity_states(conn: Connection, entity_id_or_name: str) -> list[EntityState]:
    """List chronological state notes for an entity."""
    entity = get_entity(conn, entity_id_or_name)
    rows = conn.execute(
        select(entity_states)
        .where(entity_states.c.entity_id == entity.id)
        .order_by(entity_states.c.id.asc())
    ).mappings().fetchall()
    return [
        EntityState(
            id=int(r["id"]),
            entity_id=str(r["entity_id"]),
            scope_id=r["scope_id"],
            start_unit_id=r["start_unit_id"],
            end_unit_id=r["end_unit_id"],
            state_notes=str(r["state_notes"]),
            traits=json.loads(str(r["traits_json"])),
            updated_at=str(r["updated_at"]),
        )
        for r in rows
    ]
