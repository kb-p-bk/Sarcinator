"""Unit read/write, sliding context window, flag, attribute, and revision services."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, Connection, and_, delete, exists, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sarcinator.config.defaults import INITIAL_UNIT_STATUSES, VALID_UNIT_STATUSES
from sarcinator.db import transaction
from sarcinator.db.tables import scopes, unit_flags, unit_revisions, units
from sarcinator.errors import NotFoundError, PermissionDeniedError, ValidationError
from sarcinator.models import Unit, UnitFlag, UnitRevision, UnitWindow
from sarcinator.services._shared import (
    UNIT_BATCH_ALLOWED_KEYS,
    UNIT_BATCH_KEY_HINTS,
    append_revision,
    flatten_analysis_text,
    json_extract_clauses,
    load_flag_map,
    normalize_analysis_dict,
    normalize_unit_flags,
    resolve_scope_id,
    utc_now,
    validate_and_ensure_flag,
    validate_batch_item_keys,
)

_UNSET: Any = object()


def hydrate_units(
    conn: Connection,
    rows: Sequence[Any],
    *,
    include_target: bool = True,
) -> list[Unit]:
    """Convert unit DB mapping rows into Unit models with batch-loaded flags."""
    if not rows:
        return []

    unit_ids = [str(r["id"]) for r in rows]
    flag_rows = conn.execute(
        select(unit_flags)
        .where(unit_flags.c.unit_id.in_(unit_ids))
        .order_by(unit_flags.c.flag_name)
    ).mappings().fetchall()

    flags_by_unit: dict[str, dict[str, UnitFlag]] = {uid: {} for uid in unit_ids}
    for fr in flag_rows:
        uid = str(fr["unit_id"])
        flags_by_unit[uid][str(fr["flag_name"])] = UnitFlag(
            flag_name=str(fr["flag_name"]),
            value=json.loads(str(fr["value_json"])),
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
                analysis=json.loads(str(r["analysis_json"] or "{}")) if include_target else {},
                status=str(r["status"]),
                attributes=json.loads(str(r["attributes_json"])),
                flags=flags_by_unit[uid],
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
        )
    return result


def get_unit(conn: Connection, unit_id: str, *, include_target: bool = True) -> Unit:
    """Fetch a single unit by ID."""
    row = conn.execute(select(units).where(units.c.id == unit_id)).mappings().fetchone()
    if row is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")
    return hydrate_units(conn, [row], include_target=include_target)[0]


def build_unit_filter_clauses(
    conn: Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    flags_any: list[str] | None = None,
    exclude_flags_for_any: tuple[str, ...] | list[str] | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    seq_min: int | None = None,
    seq_max: int | None = None,
) -> list[ColumnElement[bool]]:
    """Build SQLAlchemy WHERE expressions for unit queries."""
    clauses: list[ColumnElement[bool]] = []

    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        clauses.append(units.c.scope_id == scope_id)

    if status is not None:
        clauses.append(units.c.status == status)

    if seq_min is not None:
        clauses.append(units.c.seq >= int(seq_min))

    if seq_max is not None:
        clauses.append(units.c.seq <= int(seq_max))

    if flag is not None:
        clauses.append(
            exists(
                select(1).where(
                    and_(unit_flags.c.unit_id == units.c.id, unit_flags.c.flag_name == flag)
                )
            )
        )

    if flags_any:
        clauses.append(
            exists(
                select(1).where(
                    and_(
                        unit_flags.c.unit_id == units.c.id,
                        unit_flags.c.flag_name.in_(list(flags_any)),
                    )
                )
            )
        )

    if exclude_flags_for_any is not None:
        clauses.append(
            exists(
                select(1).where(
                    and_(
                        unit_flags.c.unit_id == units.c.id,
                        unit_flags.c.flag_name.notin_(list(exclude_flags_for_any)),
                    )
                )
            )
        )

    if without_flag is not None:
        clauses.append(
            ~exists(
                select(1).where(
                    and_(
                        unit_flags.c.unit_id == units.c.id,
                        unit_flags.c.flag_name == without_flag,
                    )
                )
            )
        )

    clauses.extend(json_extract_clauses(units.c.attributes_json, attr_filters))
    return clauses


TERMINAL_PROGRESS_FLAGS = ("translated", "edited", "annotated", "reviewed", "locked")
VALID_UNIT_ORDER_BY = ("seq", "updated_at_desc", "updated_at_asc")


def count_units(
    conn: Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    flags_any: list[str] | None = None,
    exclude_flags_for_any: tuple[str, ...] | list[str] | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    seq_min: int | None = None,
    seq_max: int | None = None,
) -> int:
    """Count units matching the same filters as list_units."""
    clauses = build_unit_filter_clauses(
        conn,
        scope=scope,
        flag=flag,
        flags_any=flags_any,
        exclude_flags_for_any=exclude_flags_for_any,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
        seq_min=seq_min,
        seq_max=seq_max,
    )
    return int(conn.execute(select(func.count()).select_from(units).where(*clauses)).scalar_one())


def list_units(
    conn: Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    flags_any: list[str] | None = None,
    exclude_flags_for_any: tuple[str, ...] | list[str] | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    seq_min: int | None = None,
    seq_max: int | None = None,
    order_by: str = "seq",
    limit: int = 100,
    offset: int = 0,
    include_target: bool = True,
) -> list[Unit]:
    """Query units with flexible flag, attribute, ordering, and pagination options."""
    if order_by not in VALID_UNIT_ORDER_BY:
        raise ValidationError(
            f"Invalid order_by={order_by!r}; expected one of {VALID_UNIT_ORDER_BY}"
        )

    clauses = build_unit_filter_clauses(
        conn,
        scope=scope,
        flag=flag,
        flags_any=flags_any,
        exclude_flags_for_any=exclude_flags_for_any,
        without_flag=without_flag,
        status=status,
        attr_filters=attr_filters,
        seq_min=seq_min,
        seq_max=seq_max,
    )
    if order_by in ("updated_at_desc", "updated_at_asc"):
        latest_rev_sq = func.coalesce(
            select(func.max(unit_revisions.c.id))
            .where(unit_revisions.c.unit_id == units.c.id)
            .scalar_subquery(),
            0,
        )
        if order_by == "updated_at_desc":
            order_cols = (units.c.updated_at.desc(), latest_rev_sq.desc(), units.c.id.desc())
        else:
            order_cols = (units.c.updated_at.asc(), latest_rev_sq.asc(), units.c.id.asc())
    else:
        order_cols = (scopes.c.seq.asc(), units.c.seq.asc(), units.c.id.asc())

    stmt = (
        select(units)
        .join(scopes, scopes.c.id == units.c.scope_id)
        .where(*clauses)
        .order_by(*order_cols)
        .limit(int(limit))
        .offset(int(offset))
    )
    rows = conn.execute(stmt).mappings().fetchall()
    return hydrate_units(conn, rows, include_target=include_target)


def next_unit(
    conn: Connection,
    *,
    scope: str | None = None,
    flag: str | None = None,
    without_flag: str | None = None,
    status: str | None = None,
    attr_filters: dict[str, Any] | None = None,
    include_target: bool = True,
) -> Unit | None:
    """Return the next unit matching filters, or None if no match exists."""
    found = list_units(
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
    return found[0] if found else None


def get_unit_window(
    conn: Connection,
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
        select(units, scopes.c.seq.label("scope_seq"))
        .join(scopes, scopes.c.id == units.c.scope_id)
        .where(units.c.id == unit_id)
    ).mappings().fetchone()
    if center_row is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")

    scope_seq = int(center_row["scope_seq"])
    unit_seq = int(center_row["seq"])
    scope_id = str(center_row["scope_id"])

    if same_scope_only:
        before_rows = conn.execute(
            select(units)
            .where(units.c.scope_id == scope_id, units.c.seq < unit_seq)
            .order_by(units.c.seq.desc(), units.c.id.desc())
            .limit(int(before))
        ).mappings().fetchall()
        after_rows = conn.execute(
            select(units)
            .where(units.c.scope_id == scope_id, units.c.seq > unit_seq)
            .order_by(units.c.seq.asc(), units.c.id.asc())
            .limit(int(after))
        ).mappings().fetchall()
    else:
        before_rows = conn.execute(
            select(units)
            .join(scopes, scopes.c.id == units.c.scope_id)
            .where(
                or_(
                    scopes.c.seq < scope_seq,
                    and_(scopes.c.seq == scope_seq, units.c.seq < unit_seq),
                    and_(
                        scopes.c.seq == scope_seq,
                        units.c.seq == unit_seq,
                        units.c.id < unit_id,
                    ),
                )
            )
            .order_by(scopes.c.seq.desc(), units.c.seq.desc(), units.c.id.desc())
            .limit(int(before))
        ).mappings().fetchall()
        after_rows = conn.execute(
            select(units)
            .join(scopes, scopes.c.id == units.c.scope_id)
            .where(
                or_(
                    scopes.c.seq > scope_seq,
                    and_(scopes.c.seq == scope_seq, units.c.seq > unit_seq),
                    and_(
                        scopes.c.seq == scope_seq,
                        units.c.seq == unit_seq,
                        units.c.id > unit_id,
                    ),
                )
            )
            .order_by(scopes.c.seq.asc(), units.c.seq.asc(), units.c.id.asc())
            .limit(int(after))
        ).mappings().fetchall()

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


def _is_unit_locked(conn: Connection, row: Any) -> bool:
    if str(row["status"]) == "locked":
        return True
    val_json = conn.execute(
        select(unit_flags.c.value_json).where(
            unit_flags.c.unit_id == row["id"], unit_flags.c.flag_name == "locked"
        )
    ).scalar_one_or_none()
    if val_json is None:
        return False
    return bool(json.loads(str(val_json)))


def _apply_flag_changes_tx(
    conn: Connection,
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
            select(unit_flags.c.value_json).where(
                unit_flags.c.unit_id == unit_id, unit_flags.c.flag_name == flag_name
            )
        ).scalar_one_or_none()
        new_val_json = json.dumps(flag_val, ensure_ascii=False)
        old_val_json = str(prev) if prev is not None else None

        stmt = sqlite_insert(unit_flags).values(
            unit_id=unit_id,
            flag_name=flag_name,
            value_json=new_val_json,
            note=flag_note,
            set_by_agent=agent_id,
            set_by_role=role,
            updated_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[unit_flags.c.unit_id, unit_flags.c.flag_name],
            set_={
                "value_json": stmt.excluded.value_json,
                "note": func.iif(
                    stmt.excluded.note != "", stmt.excluded.note, unit_flags.c.note
                ),
                "set_by_agent": stmt.excluded.set_by_agent,
                "set_by_role": stmt.excluded.set_by_role,
                "updated_at": stmt.excluded.updated_at,
            },
        )
        conn.execute(stmt)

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
            select(unit_flags.c.value_json).where(
                unit_flags.c.unit_id == unit_id, unit_flags.c.flag_name == flag_name
            )
        ).scalar_one_or_none()
        if prev is not None:
            conn.execute(
                delete(unit_flags).where(
                    unit_flags.c.unit_id == unit_id, unit_flags.c.flag_name == flag_name
                )
            )
            append_revision(
                conn,
                unit_id=unit_id,
                field=f"flag:{flag_name}",
                old_value=str(prev),
                new_value=None,
                reason=reason,
                agent_id=agent_id,
                role=role,
                created_at=now,
            )


def _put_unit_tx(
    conn: Connection,
    unit_id: str,
    *,
    target_text: str | Any = _UNSET,
    notes: str | Any = _UNSET,
    analysis: dict[str, Any] | Any = _UNSET,
    merge_analysis: bool = True,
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
    now: str,
) -> None:
    row = conn.execute(select(units).where(units.c.id == unit_id)).mappings().fetchone()
    if row is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")

    if _is_unit_locked(conn, row) and not force_locked:
        raise PermissionDeniedError(
            f"Unit {unit_id!r} is locked; cannot overwrite without editor/final privileges"
        )

    old_target = str(row["target_text"])
    old_notes = str(row["notes"])
    old_analysis_json = str(row["analysis_json"] or "{}")
    old_analysis_text = str(row["analysis_text"] or "")
    old_status = str(row["status"])
    old_attrs_json = str(row["attributes_json"])

    new_target = old_target if target_text is _UNSET else str(target_text)
    new_notes = old_notes if notes is _UNSET else str(notes)

    if analysis is _UNSET:
        new_analysis_json = old_analysis_json
        new_analysis_text = old_analysis_text
        has_nonempty_analysis = bool(json.loads(old_analysis_json))
    else:
        existing_analysis = json.loads(old_analysis_json)
        merged_analysis = normalize_analysis_dict(
            analysis, existing_analysis, merge=merge_analysis
        )
        new_analysis_json = json.dumps(merged_analysis, ensure_ascii=False)
        new_analysis_text = flatten_analysis_text(merged_analysis)
        has_nonempty_analysis = bool(merged_analysis)

    if status is _UNSET:
        wrote_content = (
            (target_text is not _UNSET and bool(new_target.strip()))
            or (analysis is not _UNSET and has_nonempty_analysis)
        )
        if wrote_content and old_status in INITIAL_UNIT_STATUSES:
            new_status = "draft"
        else:
            new_status = old_status
    else:
        new_status = str(status)
        if new_status not in VALID_UNIT_STATUSES:
            raise ValidationError(
                f"Invalid status={new_status!r}; expected one of {VALID_UNIT_STATUSES}"
            )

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
        update(units)
        .where(units.c.id == unit_id)
        .values(
            target_text=new_target,
            notes=new_notes,
            analysis_json=new_analysis_json,
            analysis_text=new_analysis_text,
            status=new_status,
            attributes_json=new_attrs_json,
            updated_at=now,
        )
    )

    for field_name, old_v, new_v in (
        ("target_text", old_target, new_target),
        ("notes", old_notes, new_notes),
        ("analysis_json", old_analysis_json, new_analysis_json),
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


def put_unit(
    conn: Connection,
    unit_id: str,
    *,
    target_text: str | Any = _UNSET,
    notes: str | Any = _UNSET,
    analysis: dict[str, Any] | Any = _UNSET,
    merge_analysis: bool = True,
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
    """Update a unit's target_text, notes, structured analysis, status, flags, or attributes with revision tracking."""
    now = utc_now()
    with transaction(conn):
        _put_unit_tx(
            conn,
            unit_id,
            target_text=target_text,
            notes=notes,
            analysis=analysis,
            merge_analysis=merge_analysis,
            status=status,
            set_flags=set_flags,
            clear_flags=clear_flags,
            attributes=attributes,
            merge_attributes=merge_attributes,
            auto_define_flags=auto_define_flags,
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
            now=now,
        )

    return get_unit(conn, unit_id)


def put_units_batch(
    conn: Connection,
    updates: list[dict[str, Any]],
    *,
    auto_define_flags: bool = True,
    agent_id: str = "user",
    role: str = "admin",
    force_locked: bool = False,
) -> list[Unit]:
    """Atomically apply multiple unit updates inside a single database transaction."""
    if not isinstance(updates, list) or not updates:
        raise ValidationError("updates must be a non-empty list of unit update objects")

    now = utc_now()
    touched_ids: list[str] = []
    with transaction(conn):
        for idx, item in enumerate(updates):
            validate_batch_item_keys(
                item,
                idx,
                allowed_keys=UNIT_BATCH_ALLOWED_KEYS,
                required_keys=("unit_id",),
                key_hints=UNIT_BATCH_KEY_HINTS,
                label="Batch update item",
            )
            uid = str(item["unit_id"]).strip()
            _put_unit_tx(
                conn,
                uid,
                target_text=item["target_text"] if item.get("target_text") is not None else _UNSET,
                notes=item["notes"] if item.get("notes") is not None else _UNSET,
                analysis=item["analysis"] if item.get("analysis") is not None else _UNSET,
                merge_analysis=bool(item.get("merge_analysis", True)),
                status=item["status"] if item.get("status") is not None else _UNSET,
                set_flags=item.get("set_flags"),
                clear_flags=item.get("clear_flags"),
                attributes=item["attributes"] if item.get("attributes") is not None else _UNSET,
                merge_attributes=bool(item.get("merge_attributes", True)),
                auto_define_flags=auto_define_flags,
                reason=str(item.get("reason") or ""),
                agent_id=agent_id,
                role=role,
                force_locked=force_locked,
                now=now,
            )
            if uid not in touched_ids:
                touched_ids.append(uid)

    rows = conn.execute(select(units).where(units.c.id.in_(touched_ids))).mappings().fetchall()
    by_id = {u.id: u for u in hydrate_units(conn, rows)}
    return [by_id[uid] for uid in touched_ids if uid in by_id]


def set_unit_flags(
    conn: Connection,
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
            found = conn.execute(select(units.c.id).where(units.c.id == uid)).scalar_one_or_none()
            if found is None:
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
    conn: Connection,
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


def _row_to_revision(r: Any) -> UnitRevision:
    return UnitRevision(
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


def get_unit_history(
    conn: Connection,
    unit_id: str,
    *,
    limit: int = 50,
) -> list[UnitRevision]:
    """Fetch revision history for a unit, newest first."""
    found = conn.execute(select(units.c.id).where(units.c.id == unit_id)).scalar_one_or_none()
    if found is None:
        raise NotFoundError(f"Unit not found: {unit_id!r}")
    rows = conn.execute(
        select(unit_revisions)
        .where(unit_revisions.c.unit_id == unit_id)
        .order_by(unit_revisions.c.id.desc())
        .limit(int(limit))
    ).mappings().fetchall()
    return [_row_to_revision(r) for r in rows]


def get_recent_revisions(
    conn: Connection,
    *,
    scope: str | None = None,
    unit_id: str | None = None,
    limit: int = 20,
) -> list[UnitRevision]:
    """Fetch the most recent revisions across the project or within a scope."""
    stmt = select(unit_revisions)
    if scope is not None:
        scope_id = resolve_scope_id(conn, scope)
        stmt = stmt.join(units, units.c.id == unit_revisions.c.unit_id).where(
            units.c.scope_id == scope_id
        )
    if unit_id is not None:
        stmt = stmt.where(unit_revisions.c.unit_id == unit_id)
    rows = conn.execute(
        stmt.order_by(unit_revisions.c.id.desc()).limit(int(limit))
    ).mappings().fetchall()
    return [_row_to_revision(r) for r in rows]


def revert_unit(
    conn: Connection,
    unit_id: str,
    revision_id: int,
    *,
    mode: str = "undo",
    agent_id: str = "user",
    role: str = "admin",
    force_locked: bool = False,
) -> Unit:
    """
    Revert a unit field using a recorded revision.

    - `mode="undo"` (default): undoes `revision_id` by restoring its `old_value`.
    - `mode="restore"`: restores the state produced by `revision_id` (`new_value`).
    """
    if mode not in ("undo", "restore"):
        raise ValidationError(f"Invalid revert mode={mode!r}; expected 'undo' or 'restore'")

    rev = conn.execute(
        select(unit_revisions).where(
            unit_revisions.c.id == int(revision_id),
            unit_revisions.c.unit_id == unit_id,
        )
    ).mappings().fetchone()
    if rev is None:
        raise NotFoundError(f"Revision {revision_id} not found for unit {unit_id!r}")

    field = str(rev["field"])
    target_val = rev["old_value"] if mode == "undo" else rev["new_value"]
    reason = f"{mode}_rev_{revision_id}"

    if field == "target_text":
        return put_unit(
            conn,
            unit_id,
            target_text=target_val or "",
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "notes":
        return put_unit(
            conn,
            unit_id,
            notes=target_val or "",
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "status":
        return put_unit(
            conn,
            unit_id,
            status=target_val or "untranslated",
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "analysis_json":
        return put_unit(
            conn,
            unit_id,
            analysis=json.loads(target_val or "{}"),
            merge_analysis=False,
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field == "attributes_json":
        return put_unit(
            conn,
            unit_id,
            attributes=json.loads(target_val or "{}"),
            merge_attributes=False,
            reason=reason,
            agent_id=agent_id,
            role=role,
            force_locked=force_locked,
        )
    if field.startswith("flag:"):
        flag_name = field.removeprefix("flag:")
        if target_val is None:
            return set_unit_flags(
                conn,
                [unit_id],
                clear_flags=[flag_name],
                reason=reason,
                agent_id=agent_id,
                role=role,
            )[0]
        return set_unit_flags(
            conn,
            [unit_id],
            set_flags={flag_name: json.loads(target_val)},
            reason=reason,
            agent_id=agent_id,
            role=role,
        )[0]

    raise ValidationError(f"Unsupported revision field for revert: {field!r}")
