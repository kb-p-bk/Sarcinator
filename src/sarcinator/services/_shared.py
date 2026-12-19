"""Shared SQLAlchemy Core helpers across Sarcinator services."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Column, ColumnElement, Connection, func, insert, or_, select

from sarcinator.db.tables import flag_definitions, scopes, unit_revisions
from sarcinator.errors import NotFoundError, ValidationError
from sarcinator.models import FlagDefinition


def utc_now() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).isoformat()


def resolve_scope_id(conn: Connection, scope_ref: str | None) -> str | None:
    """Resolve a scope slug or id to its canonical scope.id, or None if scope_ref is None."""
    if scope_ref is None:
        return None
    clean = str(scope_ref).strip()
    if not clean:
        return None
    val = conn.execute(
        select(scopes.c.id).where(or_(scopes.c.id == clean, scopes.c.slug == clean))
    ).scalar_one_or_none()
    if val is None:
        raise NotFoundError(f"Scope not found: {scope_ref!r}")
    return str(val)


def load_flag_map(conn: Connection) -> dict[str, FlagDefinition]:
    """Load all flag definitions indexed by name."""
    rows = conn.execute(select(flag_definitions)).mappings().fetchall()
    return {
        str(row["name"]): FlagDefinition(
            name=str(row["name"]),
            description=str(row["description"]),
            value_type=str(row["value_type"]),
            allowed_values=json.loads(str(row["allowed_values_json"])),
            category=str(row["category"]),
        )
        for row in rows
    }


def normalize_unit_flags(raw_flags: Any) -> list[tuple[str, Any, str]]:
    """Normalize list[str | dict] or dict[str, Any] into [(flag_name, value, note), ...]."""
    if not raw_flags:
        return []
    normalized: list[tuple[str, Any, str]] = []
    if isinstance(raw_flags, list):
        for item in raw_flags:
            if isinstance(item, str):
                name = item.strip()
                if not name:
                    raise ValidationError("Flag name cannot be empty")
                normalized.append((name, True, ""))
            elif isinstance(item, dict):
                name = str(item.get("name", "")).strip()
                if not name:
                    raise ValidationError("Flag object requires 'name'")
                normalized.append((name, item.get("value", True), str(item.get("note", ""))))
            else:
                raise ValidationError(f"Invalid flag entry: {item!r}")
    elif isinstance(raw_flags, dict):
        for name, val in raw_flags.items():
            clean_name = str(name).strip()
            if not clean_name:
                raise ValidationError("Flag name cannot be empty")
            if isinstance(val, dict) and ("value" in val or "note" in val):
                normalized.append((clean_name, val.get("value", True), str(val.get("note", ""))))
            else:
                normalized.append((clean_name, val, ""))
    else:
        raise ValidationError(f"flags must be a list or dict, got {type(raw_flags).__name__}")
    return normalized


def validate_and_ensure_flag(
    conn: Connection,
    flag_map: dict[str, FlagDefinition],
    flag_name: str,
    value: Any,
    auto_define_flags: bool,
    now: str,
) -> int:
    """Validate flag value against schema (or auto-define if allowed). Returns 1 if newly defined."""
    defined_now = 0
    fl = flag_map.get(flag_name)
    if fl is None:
        if not auto_define_flags:
            raise ValidationError(f"Undefined flag {flag_name!r} (auto_define_flags=False)")
        inferred_type = "bool" if isinstance(value, bool) else "string"
        fl = FlagDefinition(name=flag_name, value_type=inferred_type, category="custom")
        conn.execute(
            insert(flag_definitions).values(
                name=fl.name,
                description=fl.description,
                value_type=fl.value_type,
                allowed_values_json="[]",
                category=fl.category,
                created_at=now,
            )
        )
        flag_map[flag_name] = fl
        defined_now = 1

    if fl.value_type == "enum" and str(value) not in fl.allowed_values:
        raise ValidationError(
            f"Invalid value {value!r} for enum flag {flag_name!r}; allowed={fl.allowed_values}"
        )
    return defined_now


def append_revision(
    conn: Connection,
    *,
    unit_id: str,
    field: str,
    old_value: str | None,
    new_value: str | None,
    reason: str,
    agent_id: str,
    role: str,
    created_at: str,
) -> None:
    """Insert a single row into unit_revisions."""
    conn.execute(
        insert(unit_revisions).values(
            unit_id=unit_id,
            field=field,
            old_value=old_value,
            new_value=new_value,
            reason=reason,
            agent_id=agent_id,
            role=role,
            created_at=created_at,
        )
    )


def json_extract_clauses(
    column: Column[Any],
    attr_filters: dict[str, Any] | None,
) -> list[ColumnElement[bool]]:
    """Build SQLAlchemy Core WHERE expressions for JSON attribute equality filters."""
    if not attr_filters:
        return []
    clauses: list[ColumnElement[bool]] = []
    for key, val in attr_filters.items():
        clean_key = str(key).replace('"', '\\"')
        path_expr = f'$."{clean_key}"'
        if val is None:
            clauses.append(func.json_type(column, path_expr) == "null")
        elif isinstance(val, bool):
            clauses.append(func.json_extract(column, path_expr) == (1 if val else 0))
        elif isinstance(val, (dict, list)):
            clauses.append(
                func.json_extract(column, path_expr)
                == func.json(json.dumps(val, ensure_ascii=False))
            )
        else:
            clauses.append(func.json_extract(column, path_expr) == val)
    return clauses


UNIT_BATCH_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "unit_id",
        "target_text",
        "notes",
        "analysis",
        "merge_analysis",
        "status",
        "set_flags",
        "clear_flags",
        "attributes",
        "merge_attributes",
        "reason",
    }
)
UNIT_BATCH_KEY_HINTS: dict[str, str] = {
    "id": "unit_id",
    "target": "target_text",
    "note": "notes",
    "commentary": "analysis",
    "flags": "set_flags",
    "flag": "set_flags",
    "clear_flag": "clear_flags",
    "attrs": "attributes",
}


def _analysis_value_empty(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return not val.strip()
    if isinstance(val, (list, dict, tuple, set)):
        return len(val) == 0
    return False


def normalize_analysis_dict(
    incoming: Any,
    existing: dict[str, Any] | None = None,
    *,
    merge: bool = True,
) -> dict[str, Any]:
    """Normalize structured unit analysis dict, dropping keys cleared via None/empty values."""
    if not isinstance(incoming, dict):
        raise ValidationError("analysis must be a dictionary")
    out: dict[str, Any] = dict(existing or {}) if merge else {}
    for raw_k, val in incoming.items():
        key = str(raw_k).strip()
        if not key:
            raise ValidationError("Analysis field key cannot be empty")
        if _analysis_value_empty(val):
            out.pop(key, None)
        else:
            out[key] = val
    return out


def flatten_analysis_text(analysis: dict[str, Any]) -> str:
    """Flatten structured analysis dict into searchable FTS5 text."""
    parts: list[str] = []

    def _walk(prefix: str, val: Any) -> None:
        if _analysis_value_empty(val):
            return
        if isinstance(val, dict):
            for k, sub in val.items():
                sub_key = f"{prefix}.{k}" if prefix else str(k)
                _walk(sub_key, sub)
        elif isinstance(val, (list, tuple)):
            scalars: list[str] = []
            for item in val:
                if isinstance(item, (dict, list, tuple)):
                    _walk(prefix, item)
                elif not _analysis_value_empty(item):
                    scalars.append(str(item).strip())
            if scalars:
                parts.append(f"{prefix}: {', '.join(scalars)}" if prefix else ", ".join(scalars))
        else:
            text_val = str(val).strip()
            parts.append(f"{prefix}: {text_val}" if prefix else text_val)

    _walk("", analysis)
    return "\n".join(parts)

TERM_BATCH_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "source_term",
        "target_term",
        "aliases",
        "category",
        "usage_notes",
        "case_sensitive",
        "locked",
        "scope",
        "term_id",
    }
)
TERM_BATCH_KEY_HINTS: dict[str, str] = {
    "id": "term_id",
    "source": "source_term",
    "term": "source_term",
    "target": "target_term",
    "notes": "usage_notes",
    "note": "usage_notes",
}


def validate_batch_item_keys(
    item: Any,
    idx: int,
    *,
    allowed_keys: frozenset[str],
    required_keys: tuple[str, ...] = (),
    key_hints: dict[str, str] | None = None,
    label: str = "Batch item",
) -> None:
    """Validate that a batch entry is a dict with required keys and no unknown keys."""
    if not isinstance(item, dict):
        raise ValidationError(f"{label} {idx} must be an object")
    unknown = sorted(set(item.keys()) - allowed_keys)
    if unknown:
        hints = key_hints or {}
        parts = [
            f"{k!r} (did you mean {hints[k]!r}?)" if k in hints else repr(k)
            for k in unknown
        ]
        raise ValidationError(
            f"Unknown key(s) in {label} {idx}: {', '.join(parts)}; "
            f"allowed keys: {sorted(allowed_keys)}"
        )
    for req in required_keys:
        val = item.get(req)
        if val is None or not str(val).strip():
            raise ValidationError(f"{label} {idx} requires non-empty {req!r}")
