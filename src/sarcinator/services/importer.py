"""Canonical import contract for scopes, units, flags, and custom attributes."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, delete, func, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sarcinator.db import transaction
from sarcinator.db.tables import (
    attr_definitions,
    flag_definitions,
    scopes,
    unit_flags,
    units,
)
from sarcinator.errors import ConflictError, NotFoundError, ValidationError
from sarcinator.models import AttrDefinition, FlagDefinition, ImportResult, Scope
from sarcinator.services._shared import (
    append_revision,
    flatten_analysis_text,
    load_flag_map,
    normalize_analysis_dict,
    normalize_unit_flags,
    resolve_scope_id,
    utc_now as _utc_now,
    validate_and_ensure_flag,
)

VALID_ON_CONFLICT = ("error", "skip", "update", "replace")
VALID_FLAG_TYPES = ("bool", "string", "enum")
VALID_ATTR_KINDS = ("unit", "scope", "both")
VALID_ATTR_TYPES = ("string", "int", "float", "bool", "json")


def _parse_flag_def(raw: dict[str, Any] | FlagDefinition) -> FlagDefinition:
    if isinstance(raw, FlagDefinition):
        fl = raw
    elif isinstance(raw, dict):
        name = str(raw.get("name", "")).strip()
        if not name:
            raise ValidationError("Flag definition requires a non-empty 'name'")
        fl = FlagDefinition(
            name=name,
            description=str(raw.get("description", "")),
            value_type=str(raw.get("value_type", "bool")),
            allowed_values=[str(v) for v in raw.get("allowed_values", [])],
            category=str(raw.get("category", "custom")),
        )
    else:
        raise ValidationError(f"Invalid flag definition: {raw!r}")

    if fl.value_type not in VALID_FLAG_TYPES:
        raise ValidationError(f"Invalid flag value_type {fl.value_type!r} for {fl.name!r}")
    if fl.value_type == "enum" and not fl.allowed_values:
        raise ValidationError(f"Enum flag {fl.name!r} requires non-empty allowed_values")
    return fl


def _parse_attr_def(raw: dict[str, Any] | AttrDefinition) -> AttrDefinition:
    if isinstance(raw, AttrDefinition):
        attr = raw
    elif isinstance(raw, dict):
        name = str(raw.get("name", "")).strip()
        if not name:
            raise ValidationError("Attribute definition requires a non-empty 'name'")
        attr = AttrDefinition(
            name=name,
            target_kind=str(raw.get("target_kind", "unit")),
            value_type=str(raw.get("value_type", "string")),
            description=str(raw.get("description", "")),
            default=raw.get("default"),
        )
    else:
        raise ValidationError(f"Invalid attribute definition: {raw!r}")

    if attr.target_kind not in VALID_ATTR_KINDS:
        raise ValidationError(f"Invalid target_kind {attr.target_kind!r} for {attr.name!r}")
    if attr.value_type not in VALID_ATTR_TYPES:
        raise ValidationError(f"Invalid value_type {attr.value_type!r} for {attr.name!r}")
    return attr


def _upsert_flag_tx(conn: Connection, fl: FlagDefinition, now: str) -> None:
    stmt = sqlite_insert(flag_definitions).values(
        name=fl.name,
        description=fl.description,
        value_type=fl.value_type,
        allowed_values_json=json.dumps(fl.allowed_values, ensure_ascii=False),
        category=fl.category,
        created_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[flag_definitions.c.name],
        set_={
            "description": stmt.excluded.description,
            "value_type": stmt.excluded.value_type,
            "allowed_values_json": stmt.excluded.allowed_values_json,
            "category": stmt.excluded.category,
        },
    )
    conn.execute(stmt)


def _upsert_attr_tx(conn: Connection, attr: AttrDefinition, now: str) -> None:
    stmt = sqlite_insert(attr_definitions).values(
        name=attr.name,
        target_kind=attr.target_kind,
        value_type=attr.value_type,
        description=attr.description,
        default_json=(
            None if attr.default is None else json.dumps(attr.default, ensure_ascii=False)
        ),
        created_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[attr_definitions.c.name],
        set_={
            "target_kind": stmt.excluded.target_kind,
            "value_type": stmt.excluded.value_type,
            "description": stmt.excluded.description,
            "default_json": stmt.excluded.default_json,
        },
    )
    conn.execute(stmt)


def define_flag(conn: Connection, flag_def: dict[str, Any] | FlagDefinition) -> FlagDefinition:
    """Register or update a flag definition in the database."""
    fl = _parse_flag_def(flag_def)
    with transaction(conn):
        _upsert_flag_tx(conn, fl, _utc_now())
    return fl


def list_flags(conn: Connection) -> list[FlagDefinition]:
    """Return all registered flag definitions."""
    rows = conn.execute(
        select(flag_definitions).order_by(flag_definitions.c.category, flag_definitions.c.name)
    ).mappings().fetchall()
    return [
        FlagDefinition(
            name=str(row["name"]),
            description=str(row["description"]),
            value_type=str(row["value_type"]),
            allowed_values=json.loads(str(row["allowed_values_json"])),
            category=str(row["category"]),
        )
        for row in rows
    ]


def define_attr(conn: Connection, attr_def: dict[str, Any] | AttrDefinition) -> AttrDefinition:
    """Register or update a custom attribute definition in the database."""
    attr = _parse_attr_def(attr_def)
    with transaction(conn):
        _upsert_attr_tx(conn, attr, _utc_now())
    return attr


def list_attrs(conn: Connection) -> list[AttrDefinition]:
    """Return all registered attribute definitions."""
    rows = conn.execute(
        select(attr_definitions).order_by(attr_definitions.c.name)
    ).mappings().fetchall()
    return [
        AttrDefinition(
            name=str(row["name"]),
            target_kind=str(row["target_kind"]),
            value_type=str(row["value_type"]),
            description=str(row["description"]),
            default=None if row["default_json"] is None else json.loads(str(row["default_json"])),
        )
        for row in rows
    ]


def _row_to_scope(row: Any) -> Scope:
    return Scope(
        id=str(row["id"]),
        slug=str(row["slug"]),
        parent_id=row["parent_id"],
        kind=str(row["kind"]),
        title=str(row["title"]),
        seq=int(row["seq"]),
        attributes=json.loads(str(row["attributes_json"])),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def get_scope(conn: Connection, slug_or_id: str) -> Scope:
    """Fetch a scope by slug or id."""
    row = conn.execute(
        select(scopes).where(or_(scopes.c.slug == slug_or_id, scopes.c.id == slug_or_id))
    ).mappings().fetchone()
    if row is None:
        raise NotFoundError(f"Scope not found: {slug_or_id!r}")
    return _row_to_scope(row)


def list_scopes(conn: Connection) -> list[Scope]:
    """List all scopes ordered by sequence and slug."""
    rows = conn.execute(
        select(scopes).order_by(scopes.c.seq.asc(), scopes.c.slug.asc())
    ).mappings().fetchall()
    return [_row_to_scope(r) for r in rows]


def _upsert_scope_tx(
    conn: Connection,
    scope_data: dict[str, Any],
    attr_defaults: dict[str, Any],
) -> tuple[Scope, bool]:
    slug = str(scope_data.get("slug", "")).strip()
    if not slug:
        raise ValidationError("Scope requires a non-empty 'slug'")

    existing = conn.execute(select(scopes).where(scopes.c.slug == slug)).mappings().fetchone()

    now = _utc_now()
    parent_ref = scope_data.get("parent_id") or scope_data.get("parent_slug")
    parent_id = resolve_scope_id(conn, str(parent_ref) if parent_ref else None)
    incoming_attrs = dict(scope_data.get("attributes") or {})

    if existing is None:
        scope_id = str(scope_data.get("id") or slug).strip()
        kind = str(scope_data.get("kind") or "chapter").strip()
        title = str(scope_data.get("title") or "").strip()
        if scope_data.get("seq") is not None:
            seq = int(scope_data["seq"])
        else:
            max_seq = conn.execute(select(func.coalesce(func.max(scopes.c.seq), 0))).scalar_one()
            seq = int(max_seq) + 1
        merged_attrs = {**attr_defaults, **incoming_attrs}
        conn.execute(
            insert(scopes).values(
                id=scope_id,
                slug=slug,
                parent_id=parent_id,
                kind=kind,
                title=title,
                seq=seq,
                attributes_json=json.dumps(merged_attrs, ensure_ascii=False),
                created_at=now,
                updated_at=now,
            )
        )
        row = conn.execute(select(scopes).where(scopes.c.id == scope_id)).mappings().fetchone()
        return _row_to_scope(row), True

    merged_attrs = {**json.loads(str(existing["attributes_json"])), **incoming_attrs}
    kind = str(scope_data.get("kind") or existing["kind"]).strip()
    title = str(scope_data["title"]).strip() if "title" in scope_data else str(existing["title"])
    seq = int(scope_data["seq"]) if scope_data.get("seq") is not None else int(existing["seq"])
    resolved_parent = parent_id if parent_ref is not None else existing["parent_id"]

    conn.execute(
        update(scopes)
        .where(scopes.c.id == existing["id"])
        .values(
            parent_id=resolved_parent,
            kind=kind,
            title=title,
            seq=seq,
            attributes_json=json.dumps(merged_attrs, ensure_ascii=False),
            updated_at=now,
        )
    )
    row = conn.execute(select(scopes).where(scopes.c.id == existing["id"])).mappings().fetchone()
    return _row_to_scope(row), False


def upsert_scope(conn: Connection, scope_data: dict[str, Any]) -> Scope:
    """Create or update a logical scope."""
    with transaction(conn):
        defaults = _load_attr_defaults(conn, "scope")
        scope, _ = _upsert_scope_tx(conn, scope_data, defaults)
        return scope


def _load_attr_defaults(conn: Connection, target_kind: str) -> dict[str, Any]:
    rows = conn.execute(
        select(attr_definitions.c.name, attr_definitions.c.default_json).where(
            attr_definitions.c.default_json.is_not(None),
            or_(
                attr_definitions.c.target_kind == target_kind,
                attr_definitions.c.target_kind == "both",
            ),
        )
    ).mappings().fetchall()
    return {str(row["name"]): json.loads(str(row["default_json"])) for row in rows}


def _apply_bundle_tx(
    conn: Connection,
    bundle: dict[str, Any],
    result: ImportResult,
    *,
    on_conflict: str,
    overwrite_target: bool,
    auto_define_flags: bool,
    default_initial_status: str = "untranslated",
    replaced_scopes: set[str] | None = None,
    agent_id: str,
    role: str,
) -> None:
    now = _utc_now()

    for raw_flag in bundle.get("flag_definitions", []):
        _upsert_flag_tx(conn, _parse_flag_def(raw_flag), now)
        result.flags_defined += 1

    for raw_attr in bundle.get("attr_definitions", []):
        _upsert_attr_tx(conn, _parse_attr_def(raw_attr), now)
        result.attrs_defined += 1

    scope_data = bundle.get("scope")
    if not isinstance(scope_data, dict):
        raise ValidationError("Import bundle requires a 'scope' object")

    scope_defaults = _load_attr_defaults(conn, "scope")
    unit_defaults = _load_attr_defaults(conn, "unit")
    flag_map = load_flag_map(conn)

    scope, created_scope = _upsert_scope_tx(conn, scope_data, scope_defaults)
    if created_scope:
        result.scopes_created += 1
    else:
        result.scopes_updated += 1
        if on_conflict == "replace" and (
            replaced_scopes is None or scope.id not in replaced_scopes
        ):
            del_res = conn.execute(delete(units).where(units.c.scope_id == scope.id))
            result.units_deleted += int(del_res.rowcount or 0)
            if replaced_scopes is not None:
                replaced_scopes.add(scope.id)

    max_seq = conn.execute(
        select(func.coalesce(func.max(units.c.seq), 0)).where(units.c.scope_id == scope.id)
    ).scalar_one()
    next_seq = int(max_seq) + 1

    units_raw = bundle.get("units", [])
    if not isinstance(units_raw, list):
        raise ValidationError("'units' in import bundle must be a list")

    for raw_unit in units_raw:
        if not isinstance(raw_unit, dict):
            raise ValidationError(
                f"Each unit entry must be an object, got {type(raw_unit).__name__}"
            )
        source_text = raw_unit.get("source_text")
        if not isinstance(source_text, str) or not source_text.strip():
            raise ValidationError("Each unit requires a non-empty string 'source_text'")

        if raw_unit.get("seq") is not None:
            seq = int(raw_unit["seq"])
            if seq >= next_seq:
                next_seq = seq + 1
        else:
            seq = next_seq
            next_seq += 1

        unit_id = str(raw_unit.get("id") or f"{scope.slug}.u{seq:04d}").strip()
        target_text = str(raw_unit.get("target_text") or "")
        notes = str(raw_unit.get("notes") or "")
        raw_analysis = raw_unit.get("analysis")
        incoming_analysis = (
            normalize_analysis_dict(raw_analysis, merge=False)
            if raw_analysis is not None
            else {}
        )
        status = str(
            raw_unit.get("status")
            or ("draft" if (target_text.strip() or incoming_analysis) else default_initial_status)
        )
        incoming_attrs = dict(raw_unit.get("attributes") or {})
        unit_flags_list = normalize_unit_flags(raw_unit.get("flags"))

        existing = conn.execute(
            select(units).where(
                or_(
                    units.c.id == unit_id,
                    (units.c.scope_id == scope.id) & (units.c.seq == seq),
                )
            )
        ).mappings().fetchone()

        if existing is not None:
            if on_conflict == "error":
                raise ConflictError(
                    f"Unit already exists (id={existing['id']!r}, scope={scope.slug!r}, seq={seq})"
                )
            if on_conflict == "skip":
                result.units_skipped += 1
                continue

            target_id = str(existing["id"])
            old_source = str(existing["source_text"])
            old_target = str(existing["target_text"])
            old_analysis_json = str(existing["analysis_json"] or "{}")
            merged_attrs = {**json.loads(str(existing["attributes_json"])), **incoming_attrs}
            merged_analysis = (
                normalize_analysis_dict(
                    incoming_analysis, json.loads(old_analysis_json), merge=True
                )
                if incoming_analysis
                else json.loads(old_analysis_json)
            )
            new_analysis_json = json.dumps(merged_analysis, ensure_ascii=False)
            new_analysis_text = flatten_analysis_text(merged_analysis)
            new_target = (
                target_text
                if (overwrite_target or (target_text and not old_target))
                else old_target
            )
            new_notes = notes or str(existing["notes"])
            new_status = str(raw_unit.get("status") or existing["status"])

            conn.execute(
                update(units)
                .where(units.c.id == target_id)
                .values(
                    source_text=source_text,
                    target_text=new_target,
                    notes=new_notes,
                    analysis_json=new_analysis_json,
                    analysis_text=new_analysis_text,
                    status=new_status,
                    attributes_json=json.dumps(merged_attrs, ensure_ascii=False),
                    updated_at=now,
                )
            )
            if old_source != source_text:
                append_revision(
                    conn,
                    unit_id=target_id,
                    field="source_text",
                    old_value=old_source,
                    new_value=source_text,
                    reason="import_update",
                    agent_id=agent_id,
                    role=role,
                    created_at=now,
                )
            if old_target != new_target:
                append_revision(
                    conn,
                    unit_id=target_id,
                    field="target_text",
                    old_value=old_target,
                    new_value=new_target,
                    reason="import_update",
                    agent_id=agent_id,
                    role=role,
                    created_at=now,
                )
            if old_analysis_json != new_analysis_json:
                append_revision(
                    conn,
                    unit_id=target_id,
                    field="analysis_json",
                    old_value=old_analysis_json,
                    new_value=new_analysis_json,
                    reason="import_update",
                    agent_id=agent_id,
                    role=role,
                    created_at=now,
                )
            result.units_updated += 1
            active_unit_id = target_id
        else:
            merged_attrs = {**unit_defaults, **incoming_attrs}
            conn.execute(
                insert(units).values(
                    id=unit_id,
                    scope_id=scope.id,
                    seq=seq,
                    source_text=source_text,
                    target_text=target_text,
                    notes=notes,
                    analysis_json=json.dumps(incoming_analysis, ensure_ascii=False),
                    analysis_text=flatten_analysis_text(incoming_analysis),
                    status=status,
                    attributes_json=json.dumps(merged_attrs, ensure_ascii=False),
                    created_at=now,
                    updated_at=now,
                )
            )
            result.units_inserted += 1
            active_unit_id = unit_id

        result.unit_ids.append(active_unit_id)

        for flag_name, flag_val, flag_note in unit_flags_list:
            result.flags_defined += validate_and_ensure_flag(
                conn, flag_map, flag_name, flag_val, auto_define_flags, now
            )
            f_stmt = sqlite_insert(unit_flags).values(
                unit_id=active_unit_id,
                flag_name=flag_name,
                value_json=json.dumps(flag_val, ensure_ascii=False),
                note=flag_note,
                set_by_agent=agent_id,
                set_by_role=role,
                updated_at=now,
            )
            f_stmt = f_stmt.on_conflict_do_update(
                index_elements=[unit_flags.c.unit_id, unit_flags.c.flag_name],
                set_={
                    "value_json": f_stmt.excluded.value_json,
                    "note": func.iif(
                        f_stmt.excluded.note != "", f_stmt.excluded.note, unit_flags.c.note
                    ),
                    "set_by_agent": f_stmt.excluded.set_by_agent,
                    "set_by_role": f_stmt.excluded.set_by_role,
                    "updated_at": f_stmt.excluded.updated_at,
                },
            )
            conn.execute(f_stmt)
            result.flags_applied += 1


def _normalize_records_to_bundles(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert flat unit records or scope-unit bundles into a list of canonical bundles."""
    bundles: list[dict[str, Any]] = []
    grouped: dict[str, dict[str, Any]] = {}

    for rec in records:
        if not isinstance(rec, dict):
            raise ValidationError(
                f"Import record must be a JSON object, got {type(rec).__name__}"
            )
        if "scope" in rec and "units" in rec:
            bundles.append(rec)
            continue

        scope_slug = str(rec.get("scope_slug") or "").strip()
        if not scope_slug:
            raise ValidationError(
                "Record must either contain {'scope', 'units'} or a flat unit with 'scope_slug'"
            )
        if scope_slug not in grouped:
            grouped[scope_slug] = {
                "scope": {
                    "slug": scope_slug,
                    "title": str(rec.get("scope_title") or ""),
                    "kind": str(rec.get("scope_kind") or "chapter"),
                },
                "units": [],
            }
            bundles.append(grouped[scope_slug])
        unit_entry = {
            k: v
            for k, v in rec.items()
            if k not in ("scope_slug", "scope_title", "scope_kind")
        }
        grouped[scope_slug]["units"].append(unit_entry)

    return bundles


def import_bundle(
    conn: Connection,
    payload: dict[str, Any] | list[dict[str, Any]],
    *,
    on_conflict: str = "error",
    overwrite_target: bool = False,
    auto_define_flags: bool = True,
    default_initial_status: str = "untranslated",
    agent_id: str = "user",
    role: str = "admin",
) -> ImportResult:
    """Import one or more canonical scope/unit bundles inside a single transaction."""
    if on_conflict not in VALID_ON_CONFLICT:
        raise ValidationError(
            f"Invalid on_conflict={on_conflict!r}; expected one of {VALID_ON_CONFLICT}"
        )

    records = payload if isinstance(payload, list) else [payload]
    bundles = _normalize_records_to_bundles(records)
    result = ImportResult()
    replaced_scopes: set[str] = set()

    with transaction(conn):
        for bundle in bundles:
            _apply_bundle_tx(
                conn,
                bundle,
                result,
                on_conflict=on_conflict,
                overwrite_target=overwrite_target,
                auto_define_flags=auto_define_flags,
                default_initial_status=default_initial_status,
                replaced_scopes=replaced_scopes,
                agent_id=agent_id,
                role=role,
            )
    return result


def import_jsonl(
    conn: Connection,
    jsonl_text: str,
    *,
    on_conflict: str = "error",
    overwrite_target: bool = False,
    auto_define_flags: bool = True,
    default_initial_status: str = "untranslated",
    agent_id: str = "user",
    role: str = "admin",
) -> ImportResult:
    """Import newline-delimited JSON bundles or flat unit records."""
    records: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(jsonl_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Invalid JSON on line {line_no}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValidationError(f"JSONL line {line_no} must be a JSON object")
        records.append(obj)

    return import_bundle(
        conn,
        records,
        on_conflict=on_conflict,
        overwrite_target=overwrite_target,
        auto_define_flags=auto_define_flags,
        default_initial_status=default_initial_status,
        agent_id=agent_id,
        role=role,
    )


def import_json_file(
    conn: Connection,
    path: Path | str,
    *,
    on_conflict: str = "error",
    overwrite_target: bool = False,
    auto_define_flags: bool = True,
    default_initial_status: str = "untranslated",
    agent_id: str = "user",
    role: str = "admin",
) -> ImportResult:
    """Import a .json or .jsonl file using the canonical import contract."""
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8")
    if file_path.suffix.lower() == ".jsonl":
        return import_jsonl(
            conn,
            text,
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            auto_define_flags=auto_define_flags,
            default_initial_status=default_initial_status,
            agent_id=agent_id,
            role=role,
        )
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid JSON in {file_path}: {exc}") from exc
    if not isinstance(parsed, (dict, list)):
        raise ValidationError(f"Top-level JSON in {file_path} must be an object or array")
    return import_bundle(
        conn,
        parsed,
        on_conflict=on_conflict,
        overwrite_target=overwrite_target,
        auto_define_flags=auto_define_flags,
        default_initial_status=default_initial_status,
        agent_id=agent_id,
        role=role,
    )
