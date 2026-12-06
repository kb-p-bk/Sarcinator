"""Unit read/write, sliding context window, flag, attribute, and revision services."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from sarcinator.db import transaction
from sarcinator.errors import NotFoundError, PermissionDeniedError, ValidationError
from sarcinator.models import Unit, UnitFlag, UnitRevision, UnitWindow
from sarcinator.services._shared import (
    append_revision,
    json_extract_filter,
    load_flag_map,
    normalize_unit_flags,
    resolve_scope_id,
    utc_now,
    validate_and_ensure_flag,
)

_UNSET: Any = object()


def hydrate_units(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    *,
    include_target: bool = True,
) -> list[Unit]:
    """Convert unit DB rows into Unit models with batch-loaded flags."""
    if not rows:
        return []

    unit_ids = [str(r["id"]) for r in rows]
    placeholders = ", ".join("?" for _ in unit_ids)
    flag_rows = conn.execute(
        f"SELECT * FROM unit_flags WHERE unit_id IN ({placeholders}) ORDER BY flag_name",
        unit_ids,
    ).fetchall()

    flags_by_unit: dict[str, dict[str, UnitFlag]] = {uid: {} for uid in unit_ids}
    for fr in flag_rows:
        uid = str(fr["unit_id"])
        flags_by_unit[uid][str(fr["flag_name"])] = UnitFlag(
            flag_name=str(fr["flag_name"]),
            value=json.loads(fr["value_json"]),
            note=str(fr["note"]),
            set_by_agent=str(fr["set_by_agent"]),
            set_by_role=str(fr["set_by_role"]),
            updated_at=str(fr["updated_at"]),
        )

    result: list[Unit] = []
    for r in rows:
        uid = str(r["id"])
        result.append(
            Unit(
                id=uid,
                scope_id=str(r["scope_id"]),
                seq=int(r["seq"]),
                source_text=str(r["source_text"]),
                target_text=str(r["target_text"]) if include_target else "",
                notes=str(r["notes"]) if include_target else "",
                status=str(r["status"]),
                attributes=json.loads(r["attributes_json"]),
                flags=flags_by_unit[uid],
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
        )
    return result


def get_unit(conn: sqlite3.Connection, unit_id: str, *, include_target: bool = True) -> Unit:
    """Fetch a single unit by ID."""
    row = conn.execute("SELECT * FROM units WHERE id = ?", (unit_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")
    return hydrate_units(conn, [row], include_target=include_target)[0]


def _build_unit_filters(
    conn: sqlite3.Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    seq_min: int | None = None,
    seq_max: int | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        clauses.append("u.scope_id = ?")
        params.append(scope_id)

    if status is not None:
        clauses.append("u.status = ?")
        params.append(status)

    if seq_min is not None:
        clauses.append("u.seq >= ?")
        params.append(int(seq_min))

    if seq_max is not None:
        clauses.append("u.seq <= ?")
        params.append(int(seq_max))

    if flag is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM unit_flags uf WHERE uf.unit_id = u.id AND uf.flag_name = ?)"
        )
        params.append(flag)

    if without_flag is not None:
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM unit_flags uf WHERE uf.unit_id = u.id AND uf.flag_name = ?)"
        )
        params.append(without_flag)

    attr_clauses, attr_params = json_extract_filter("u.attributes_json", attr_filters)
    clauses.extend(attr_clauses)
    params.extend(attr_params)
    return clauses, params


def list_units(
    conn: sqlite3.Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    seq_min: int | None = None,
    seq_max: int | None = None,
    limit: int = 100,
    offset: int = 0,
    include_target: bool = True,
) -> list[Unit]:
    """Query units in canonical scope/sequence order with flexible flag and attribute filters."""
    clauses, params = _build_unit_filters(
        conn,
        scope=scope,
        flag=flag,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
        seq_min=seq_min,
        seq_max=seq_max,
    )
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT u.*
        FROM units u
        JOIN scopes s ON s.id = u.scope_id
        {where_sql}
        ORDER BY s.seq ASC, u.seq ASC, u.id ASC
        LIMIT ? OFFSET ?
    """
    params.extend([int(limit), int(offset)])
    rows = conn.execute(sql, params).fetchall()
    return hydrate_units(conn, rows, include_target=include_target)


def next_unit(
    conn: sqlite3.Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    include_target: bool = True,
) -> Unit | None:
    """Return the next unit matching filters, or None if no match exists."""
    units = list_units(
        conn,
        scope=scope,
        flag=flag,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
        limit=1,
        offset=0,
        include_target=include_target,
    )
    return units[0] if units else None


def get_unit_window(
    conn: sqlite3.Connection,
    unit_id: str,
    *,
    before: int = 5,
    after: int = 3,
    same_scope_only: bool = False,
    include_target: bool = True,
) -> UnitWindow:
    """Fetch a sliding context window around a unit (ordered chronologically across scopes)."""
    if before < 0 or after < 0:
        raise ValidationError("before and after must be >= 0")

    center_row = conn.execute(
        """
        SELECT u.*, s.seq AS scope_seq
        FROM units u
        JOIN scopes s ON s.id = u.scope_id
        WHERE u.id = ?
        """,
        (unit_id,),
    ).fetchone()
    if center_row is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")

    scope_seq = int(center_row["scope_seq"])
    unit_seq = int(center_row["seq"])
    scope_id = str(center_row["scope_id"])

    if same_scope_only:
        before_rows = conn.execute(
            """
            SELECT u.* FROM units u
            WHERE u.scope_id = ? AND u.seq < ?
            ORDER BY u.seq DESC, u.id DESC
            LIMIT ?
            """,
            (scope_id, unit_seq, int(before)),
        ).fetchall()
        after_rows = conn.execute(
            """
            SELECT u.* FROM units u
            WHERE u.scope_id = ? AND u.seq > ?
            ORDER BY u.seq ASC, u.id ASC
            LIMIT ?
            """,
            (scope_id, unit_seq, int(after)),
        ).fetchall()
    else:
        before_rows = conn.execute(
            """
            SELECT u.* FROM units u
            JOIN scopes s ON s.id = u.scope_id
            WHERE (s.seq < ?)
               OR (s.seq = ? AND u.seq < ?)
               OR (s.seq = ? AND u.seq = ? AND u.id < ?)
            ORDER BY s.seq DESC, u.seq DESC, u.id DESC
            LIMIT ?
            """,
            (scope_seq, scope_seq, unit_seq, scope_seq, unit_seq, unit_id, int(before)),
        ).fetchall()
        after_rows = conn.execute(
            """
            SELECT u.* FROM units u
            JOIN scopes s ON s.id = u.scope_id
            WHERE (s.seq > ?)
               OR (s.seq = ? AND u.seq > ?)
               OR (s.seq = ? AND u.seq = ? AND u.id > ?)
            ORDER BY s.seq ASC, u.seq ASC, u.id ASC
            LIMIT ?
            """,
            (scope_seq, scope_seq, unit_seq, scope_seq, unit_seq, unit_id, int(after)),
        ).fetchall()

    before_rows_ordered = list(reversed(before_rows))
    all_hydrated = hydrate_units(
        conn,
        [*before_rows_ordered, center_row, *after_rows],
        include_target=include_target,
    )
    b_len = len(before_rows_ordered)
    return UnitWindow(
        before=all_hydrated[:b_len],
        center=all_hydrated[b_len],
        after=all_hydrated[b_len + 1 :],
    )


def _is_unit_locked(conn: sqlite3.Connection, row: sqlite3.Row) -> bool:
    if str(row["status"]) == "locked":
        return True
    fl = conn.execute(
        "SELECT value_json FROM unit_flags WHERE unit_id = ? AND flag_name = 'locked'",
        (row["id"],),
    ).fetchone()
    if fl is None:
        return False
    return bool(json.loads(fl["value_json"]))


def _apply_flag_changes_tx(
    conn: sqlite3.Connection,
    unit_id: str,
    *,
    set_flags: Any = None,
    clear_flags: list[str] | None = None,
    auto_define_flags: bool = True,
    reason: str = "",
    agent_id: str = "user",
    role: str = "admin",
    now: str,
) -> None:
    flag_map = load_flag_map(conn)

    for flag_name, flag_val, flag_note in normalize_unit_flags(set_flags):
        validate_and_ensure_flag(conn, flag_map, flag_name, flag_val, auto_define_flags, now)
        prev = conn.execute(
            "SELECT value_json FROM unit_flags WHERE unit_id = ? AND flag_name = ?",
            (unit_id, flag_name),
        ).fetchone()
        new_val_json = json.dumps(flag_val, ensure_ascii=False)
        old_val_json = str(prev["value_json"]) if prev is not None else None
        conn.execute(
            """
            INSERT INTO unit_flags (unit_id, flag_name, value_json, note, set_by_agent, set_by_role, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(unit_id, flag_name) DO UPDATE SET
                value_json = excluded.value_json,
                note = CASE WHEN excluded.note != '' THEN excluded.note ELSE unit_flags.note END,
                set_by_agent = excluded.set_by_agent,
                set_by_role = excluded.set_by_role,
                updated_at = excluded.updated_at
            """,
            (unit_id, flag_name, new_val_json, flag_note, agent_id, role, now),
        )
        if old_val_json != new_val_json:
            append_revision(
                conn,
                unit_id=unit_id,
                field=f"flag:{flag_name}",
                old_value=old_val_json,
                new_value=new_val_json,
                reason=reason,
                agent_id=agent_id,
                role=role,
                created_at=now,
            )

    for flag_name in clear_flags or []:
        prev = conn.execute(
            "SELECT value_json FROM unit_flags WHERE unit_id = ? AND flag_name = ?",
            (unit_id, flag_name),
        ).fetchone()
        if prev is not None:
            conn.execute(
                "DELETE FROM unit_flags WHERE unit_id = ? AND flag_name = ?",
                (unit_id, flag_name),
            )
            append_revision(
                conn,
                unit_id=unit_id,
                field=f"flag:{flag_name}",
                old_value=str(prev["value_json"]),
                new_value=None,
                reason=reason,
                agent_id=agent_id,
                role=role,
                created_at=now,
            )


def put_unit(
    conn: sqlite3.Connection,
    unit_id: str,
    *,
    target_text: str | Any = _UNSET,
    notes: str | Any = _UNSET,
    status: str | Any = _UNSET,
    set_flags: Any = None,
    clear_flags: list[str] | None = None,
    attributes: dict[str, Any] | Any = _UNSET,
    merge_attributes: bool = True,
    auto_define_flags: bool = True,
    reason: str = "",
    agent_id: str = "user",
    role: str = "admin",
    force_locked: bool = False,
) -> Unit:
    """Update a unit's translation, notes, status, flags, or attributes with revision tracking."""
    now = utc_now()
    with transaction(conn):
        row = conn.execute("SELECT * FROM units WHERE id = ?", (unit_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Unit not found: {unit_id!r}")

        if _is_unit_locked(conn, row) and not force_locked:
            raise PermissionDeniedError(
                f"Unit {unit_id!r} is locked; cannot overwrite without editor/final privileges"
            )

        old_target = str(row["target_text"])
        old_notes = str(row["notes"])
        old_status = str(row["status"])
        old_attrs_json = str(row["attributes_json"])

        new_target = old_target if target_text is _UNSET else str(target_text)
        new_notes = old_notes if notes is _UNSET else str(notes)

        if status is _UNSET:
            if target_text is not _UNSET and new_target.strip() and old_status == "untranslated":
                new_status = "draft"
            else:
                new_status = old_status
        else:
            new_status = str(status)

        if attributes is _UNSET:
            new_attrs_json = old_attrs_json
        else:
            if not isinstance(attributes, dict):
                raise ValidationError("attributes must be a dictionary")
            merged = (
                {**json.loads(old_attrs_json), **attributes}
                if merge_attributes
                else dict(attributes)
            )
            new_attrs_json = json.dumps(merged, ensure_ascii=False)

        conn.execute(
            """
            UPDATE units
            SET target_text = ?, notes = ?, status = ?, attributes_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_target, new_notes, new_status, new_attrs_json, now, unit_id),
        )

        for field_name, old_v, new_v in (
            ("target_text", old_target, new_target),
            ("notes", old_notes, new_notes),
            ("status", old_status, new_status),
            ("attributes_json", old_attrs_json, new_attrs_json),
        ):
            if old_v != new_v:
                append_revision(
                    conn,
                    unit_id=unit_id,
                    field=field_name,
                    old_value=old_v,
                    new_value=new_v,
                    reason=reason,
                    agent_id=agent_id,
                    role=role,
                    created_at=now,
                )

        if set_flags or clear_flags:
            _apply_flag_changes_tx(
                conn,
                unit_id,
                set_flags=set_flags,
                clear_flags=clear_flags,
                auto_define_flags=auto_define_flags,
                reason=reason,
                agent_id=agent_id,
                role=role,
                now=now,
            )

    return get_unit(conn, unit_id)


def set_unit_flags(
    conn: sqlite3.Connection,
    unit_ids: str | list[str],
    *,
    set_flags: Any = None,
    clear_flags: list[str] | None = None,
    auto_define_flags: bool = True,
    reason: str = "",
    agent_id: str = "user",
    role: str = "admin",
) -> list[Unit]:
    """Set or clear flags on one or more units."""
    ids = [unit_ids] if isinstance(unit_ids, str) else list(unit_ids)
    if not ids:
        return []
    now = utc_now()
    with transaction(conn):
        for uid in ids:
            exists = conn.execute("SELECT 1 FROM units WHERE id = ?", (uid,)).fetchone()
            if exists is None:
                raise NotFoundError(f"Unit not found: {uid!r}")
            _apply_flag_changes_tx(
                conn,
                uid,
                set_flags=set_flags,
                clear_flags=clear_flags,
                auto_define_flags=auto_define_flags,
                reason=reason,
                agent_id=agent_id,
                role=role,
                now=now,
            )
    return [get_unit(conn, uid) for uid in ids]


def set_unit_attrs(
    conn: sqlite3.Connection,
    unit_id: str,
    attributes: dict[str, Any],
    *,
    merge: bool = True,
    reason: str = "",
    agent_id: str = "user",
    role: str = "admin",
) -> Unit:
    """Update custom attributes on a unit."""
    return put_unit(
        conn,
        unit_id,
        attributes=attributes,
        merge_attributes=merge,
        reason=reason,
        agent_id=agent_id,
        role=role,
        force_locked=True,
    )


def get_unit_history(
    conn: sqlite3.Connection,
    unit_id: str,
    *,
    limit: int = 50,
) -> list[UnitRevision]:
    """Fetch revision history for a unit, newest first."""
    exists = conn.execute("SELECT 1 FROM units WHERE id = ?", (unit_id,)).fetchone()
    if exists is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")
    rows = conn.execute(
        """
        SELECT * FROM unit_revisions
        WHERE unit_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (unit_id, int(limit)),
    ).fetchall()
    return [
        UnitRevision(
            id=int(r["id"]),
            unit_id=str(r["unit_id"]),
            field=str(r["field"]),
            old_value=r["old_value"],
            new_value=r["new_value"],
            reason=str(r["reason"]),
            agent_id=str(r["agent_id"]),
            role=str(r["role"]),
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]


def revert_unit(
    conn: sqlite3.Connection,
    unit_id: str,
    revision_id: int,
    *,
    agent_id: str = "user",
    role: str = "admin",
    force_locked: bool = False,
) -> Unit:
    """Revert a single unit field back to the old_value recorded in revision_id."""
    rev = conn.execute(
        "SELECT * FROM unit_revisions WHERE id = ? AND unit_id = ?",
        (int(revision_id), unit_id),
    ).fetchone()
    if rev is None:
        raise NotFoundError(f"Revision {revision_id} not found for unit {unit_id!r}")

    field = str(rev["field"])
    old_val = rev["old_value"]
    reason = f"revert_to_rev_{revision_id}"

    if field == "target_text":
        return put_unit(
            conn,
            unit_id,
            target_text=old_val or "",
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "notes":
        return put_unit(
            conn,
            unit_id,
            notes=old_val or "",
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "status":
        return put_unit(
            conn,
            unit_id,
            status=old_val or "untranslated",
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "attributes_json":
        return put_unit(
            conn,
            unit_id,
            attributes=json.loads(old_val or "{}"),
            merge_attributes=False,
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field.startswith("flag:"):
        flag_name = field.removeprefix("flag:")
        if old_val is None:
            return set_unit_flags(
                conn, [unit_id], clear_flags=[flag_name], reason=reason, agent_id=agent_id, role=role
            )[0]
        return set_unit_flags(
            conn,
            [unit_id],
            set_flags={flag_name: json.loads(old_val)},
            reason=reason,
            agent_id=agent_id,
            role=role,
        )[0]

    raise ValidationError(f"Unsupported revision field for revert: {field!r}")
