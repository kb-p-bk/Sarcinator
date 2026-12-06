"""Canonical import contract for scopes, units, flags, and custom attributes."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sarcinator.db import transaction
from sarcinator.errors import ConflictError, NotFoundError, ValidationError
from sarcinator.models import AttrDefinition, FlagDefinition, ImportResult, Scope
from sarcinator.services._shared import (
    append_revision,
    load_flag_map,
    normalize_unit_flags,
    resolve_scope_id,
    utc_now as _utc_now,
    validate_and_ensure_flag,
)

VALID_ON_CONFLICT = ("error", "skip", "update")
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


def define_flag(conn: sqlite3.Connection, flag_def: dict[str, Any] | FlagDefinition) -> FlagDefinition:
    """Register or update a flag definition in the database."""
    fl = _parse_flag_def(flag_def)
    now = _utc_now()
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO flag_definitions (name, description, value_type, allowed_values_json, category, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                description = excluded.description,
                value_type = excluded.value_type,
                allowed_values_json = excluded.allowed_values_json,
                category = excluded.category
            """,
            (
                fl.name,
                fl.description,
                fl.value_type,
                json.dumps(fl.allowed_values, ensure_ascii=False),
                fl.category,
                now,
            ),
        )
    return fl


def list_flags(conn: sqlite3.Connection) -> list[FlagDefinition]:
    """Return all registered flag definitions."""
    rows = conn.execute(
        "SELECT name, description, value_type, allowed_values_json, category FROM flag_definitions ORDER BY category, name"
    ).fetchall()
    return [
        FlagDefinition(
            name=row["name"],
            description=row["description"],
            value_type=row["value_type"],
            allowed_values=json.loads(row["allowed_values_json"]),
            category=row["category"],
        )
        for row in rows
    ]


def define_attr(conn: sqlite3.Connection, attr_def: dict[str, Any] | AttrDefinition) -> AttrDefinition:
    """Register or update a custom attribute definition in the database."""
    attr = _parse_attr_def(attr_def)
    now = _utc_now()
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO attr_definitions (name, target_kind, value_type, description, default_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                target_kind = excluded.target_kind,
                value_type = excluded.value_type,
                description = excluded.description,
                default_json = excluded.default_json
            """,
            (
                attr.name,
                attr.target_kind,
                attr.value_type,
                attr.description,
                None if attr.default is None else json.dumps(attr.default, ensure_ascii=False),
                now,
            ),
        )
    return attr


def list_attrs(conn: sqlite3.Connection) -> list[AttrDefinition]:
    """Return all registered attribute definitions."""
    rows = conn.execute(
        "SELECT name, target_kind, value_type, description, default_json FROM attr_definitions ORDER BY name"
    ).fetchall()
    return [
        AttrDefinition(
            name=row["name"],
            target_kind=row["target_kind"],
            value_type=row["value_type"],
            description=row["description"],
            default=None if row["default_json"] is None else json.loads(row["default_json"]),
        )
        for row in rows
    ]


def _row_to_scope(row: sqlite3.Row) -> Scope:
    return Scope(
        id=row["id"],
        slug=row["slug"],
        parent_id=row["parent_id"],
        kind=row["kind"],
        title=row["title"],
        seq=int(row["seq"]),
        attributes=json.loads(row["attributes_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_scope(conn: sqlite3.Connection, slug_or_id: str) -> Scope:
    """Fetch a scope by slug or id."""
    row = conn.execute(
        "SELECT * FROM scopes WHERE slug = ? OR id = ?",
        (slug_or_id, slug_or_id),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Scope not found: {slug_or_id!r}")
    return _row_to_scope(row)


def list_scopes(conn: sqlite3.Connection) -> list[Scope]:
    """List all scopes ordered by sequence and slug."""
    rows = conn.execute("SELECT * FROM scopes ORDER BY seq ASC, slug ASC").fetchall()
    return [_row_to_scope(r) for r in rows]


def _resolve_parent_id(conn: sqlite3.Connection, parent_ref: str | None) -> str | None:
    return resolve_scope_id(conn, parent_ref)


def _upsert_scope_tx(
    conn: sqlite3.Connection,
    scope_data: dict[str, Any],
    attr_defaults: dict[str, Any],
) -> tuple[Scope, bool]:
    slug = str(scope_data.get("slug", "")).strip()
    if not slug:
        raise ValidationError("Scope requires a non-empty 'slug'")

    existing = conn.execute(
        "SELECT * FROM scopes WHERE slug = ?",
        (slug,),
    ).fetchone()

    now = _utc_now()
    parent_ref = scope_data.get("parent_id") or scope_data.get("parent_slug")
    parent_id = _resolve_parent_id(conn, str(parent_ref) if parent_ref else None)
    incoming_attrs = dict(scope_data.get("attributes") or {})

    if existing is None:
        scope_id = str(scope_data.get("id") or slug).strip()
        kind = str(scope_data.get("kind") or "chapter").strip()
        title = str(scope_data.get("title") or "").strip()
        if scope_data.get("seq") is not None:
            seq = int(scope_data["seq"])
        else:
            max_row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM scopes").fetchone()
            seq = int(max_row["m"]) + 1
        merged_attrs = {**attr_defaults, **incoming_attrs}
        conn.execute(
            """
            INSERT INTO scopes (id, slug, parent_id, kind, title, seq, attributes_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scope_id,
                slug,
                parent_id,
                kind,
                title,
                seq,
                json.dumps(merged_attrs, ensure_ascii=False),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM scopes WHERE id = ?", (scope_id,)).fetchone()
        return _row_to_scope(row), True

    merged_attrs = {**json.loads(existing["attributes_json"]), **incoming_attrs}
    kind = str(scope_data.get("kind") or existing["kind"]).strip()
    title = str(scope_data["title"]).strip() if "title" in scope_data else existing["title"]
    seq = int(scope_data["seq"]) if scope_data.get("seq") is not None else int(existing["seq"])
    resolved_parent = parent_id if parent_ref is not None else existing["parent_id"]

    conn.execute(
        """
        UPDATE scopes
        SET parent_id = ?, kind = ?, title = ?, seq = ?, attributes_json = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            resolved_parent,
            kind,
            title,
            seq,
            json.dumps(merged_attrs, ensure_ascii=False),
            now,
            existing["id"],
        ),
    )
    row = conn.execute("SELECT * FROM scopes WHERE id = ?", (existing["id"],)).fetchone()
    return _row_to_scope(row), False


def upsert_scope(conn: sqlite3.Connection, scope_data: dict[str, Any]) -> Scope:
    """Create or update a logical scope."""
    with transaction(conn):
        defaults = _load_attr_defaults(conn, "scope")
        scope, _ = _upsert_scope_tx(conn, scope_data, defaults)
        return scope


def _load_attr_defaults(conn: sqlite3.Connection, target_kind: str) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT name, default_json FROM attr_definitions
        WHERE default_json IS NOT NULL AND (target_kind = ? OR target_kind = 'both')
        """,
        (target_kind,),
    ).fetchall()
    return {row["name"]: json.loads(row["default_json"]) for row in rows}


def _apply_bundle_tx(
    conn: sqlite3.Connection,
    bundle: dict[str, Any],
    result: ImportResult,
    *,
    on_conflict: str,
    overwrite_target: bool,
    auto_define_flags: bool,
    agent_id: str,
    role: str,
) -> None:
    now = _utc_now()

    for raw_flag in bundle.get("flag_definitions", []):
        fl = _parse_flag_def(raw_flag)
        conn.execute(
            """
            INSERT INTO flag_definitions (name, description, value_type, allowed_values_json, category, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                description = excluded.description,
                value_type = excluded.value_type,
                allowed_values_json = excluded.allowed_values_json,
                category = excluded.category
            """,
            (
                fl.name,
                fl.description,
                fl.value_type,
                json.dumps(fl.allowed_values, ensure_ascii=False),
                fl.category,
                now,
            ),
        )
        result.flags_defined += 1

    for raw_attr in bundle.get("attr_definitions", []):
        attr = _parse_attr_def(raw_attr)
        conn.execute(
            """
            INSERT INTO attr_definitions (name, target_kind, value_type, description, default_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                target_kind = excluded.target_kind,
                value_type = excluded.value_type,
                description = excluded.description,
                default_json = excluded.default_json
            """,
            (
                attr.name,
                attr.target_kind,
                attr.value_type,
                attr.description,
                None if attr.default is None else json.dumps(attr.default, ensure_ascii=False),
                now,
            ),
        )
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

    max_seq_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS m FROM units WHERE scope_id = ?",
        (scope.id,),
    ).fetchone()
    next_seq = int(max_seq_row["m"]) + 1

    units_raw = bundle.get("units", [])
    if not isinstance(units_raw, list):
        raise ValidationError("'units' in import bundle must be a list")

    for raw_unit in units_raw:
        if not isinstance(raw_unit, dict):
            raise ValidationError(f"Each unit entry must be an object, got {type(raw_unit).__name__}")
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
        status = str(
            raw_unit.get("status")
            or ("draft" if target_text.strip() else "untranslated")
        )
        incoming_attrs = dict(raw_unit.get("attributes") or {})
        unit_flags = normalize_unit_flags(raw_unit.get("flags"))

        existing = conn.execute(
            "SELECT * FROM units WHERE id = ? OR (scope_id = ? AND seq = ?)",
            (unit_id, scope.id, seq),
        ).fetchone()

        if existing is not None:
            if on_conflict == "error":
                raise ConflictError(
                    f"Unit already exists (id={existing['id']!r}, scope={scope.slug!r}, seq={seq})"
                )
            if on_conflict == "skip":
                result.units_skipped += 1
                continue

            # on_conflict == "update"
            target_id = str(existing["id"])
            old_source = str(existing["source_text"])
            old_target = str(existing["target_text"])
            merged_attrs = {**json.loads(existing["attributes_json"]), **incoming_attrs}
            new_target = target_text if (overwrite_target or (target_text and not old_target)) else old_target
            new_notes = notes or str(existing["notes"])
            new_status = str(raw_unit.get("status") or existing["status"])

            conn.execute(
                """
                UPDATE units
                SET source_text = ?, target_text = ?, notes = ?, status = ?, attributes_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    source_text,
                    new_target,
                    new_notes,
                    new_status,
                    json.dumps(merged_attrs, ensure_ascii=False),
                    now,
                    target_id,
                ),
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
            result.units_updated += 1
            active_unit_id = target_id
        else:
            merged_attrs = {**unit_defaults, **incoming_attrs}
            conn.execute(
                """
                INSERT INTO units (id, scope_id, seq, source_text, target_text, notes, status, attributes_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    unit_id,
                    scope.id,
                    seq,
                    source_text,
                    target_text,
                    notes,
                    status,
                    json.dumps(merged_attrs, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            result.units_inserted += 1
            active_unit_id = unit_id

        result.unit_ids.append(active_unit_id)

        for flag_name, flag_val, flag_note in unit_flags:
            result.flags_defined += validate_and_ensure_flag(
                conn, flag_map, flag_name, flag_val, auto_define_flags, now
            )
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
                (
                    active_unit_id,
                    flag_name,
                    json.dumps(flag_val, ensure_ascii=False),
                    flag_note,
                    agent_id,
                    role,
                    now,
                ),
            )
            result.flags_applied += 1


def _normalize_records_to_bundles(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert flat unit records or scope-unit bundles into a list of canonical bundles."""
    bundles: list[dict[str, Any]] = []
    grouped: dict[str, dict[str, Any]] = {}

    for rec in records:
        if not isinstance(rec, dict):
            raise ValidationError(f"Import record must be a JSON object, got {type(rec).__name__}")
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
    conn: sqlite3.Connection,
    payload: dict[str, Any] | list[dict[str, Any]],
    *,
    on_conflict: str = "error",
    overwrite_target: bool = False,
    auto_define_flags: bool = True,
    agent_id: str = "user",
    role: str = "admin",
) -> ImportResult:
    """Import one or more canonical scope/unit bundles inside a single transaction."""
    if on_conflict not in VALID_ON_CONFLICT:
        raise ValidationError(f"Invalid on_conflict={on_conflict!r}; expected one of {VALID_ON_CONFLICT}")

    records = payload if isinstance(payload, list) else [payload]
    bundles = _normalize_records_to_bundles(records)
    result = ImportResult()

    with transaction(conn):
        for bundle in bundles:
            _apply_bundle_tx(
                conn,
                bundle,
                result,
                on_conflict=on_conflict,
                overwrite_target=overwrite_target,
                auto_define_flags=auto_define_flags,
                agent_id=agent_id,
                role=role,
            )
    return result


def import_jsonl(
    conn: sqlite3.Connection,
    jsonl_text: str,
    *,
    on_conflict: str = "error",
    overwrite_target: bool = False,
    auto_define_flags: bool = True,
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
        agent_id=agent_id,
        role=role,
    )


def import_json_file(
    conn: sqlite3.Connection,
    path: Path | str,
    *,
    on_conflict: str = "error",
    overwrite_target: bool = False,
    auto_define_flags: bool = True,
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
        agent_id=agent_id,
        role=role,
    )
