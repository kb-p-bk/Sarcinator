"""Shared internal helpers across Sarcinator services."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from sarcinator.errors import NotFoundError, ValidationError
from sarcinator.models import FlagDefinition


def utc_now() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).isoformat()


def resolve_scope_id(conn: sqlite3.Connection, scope_ref: str | None) -> str | None:
    """Resolve a scope slug or id to its canonical scope.id, or None if scope_ref is None."""
    if scope_ref is None:
        return None
    clean = str(scope_ref).strip()
    if not clean:
        return None
    row = conn.execute(
        "SELECT id FROM scopes WHERE id = ? OR slug = ?",
        (clean, clean),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Scope not found: {scope_ref!r}")
    return str(row["id"])


def load_flag_map(conn: sqlite3.Connection) -> dict[str, FlagDefinition]:
    """Load all flag definitions indexed by name."""
    rows = conn.execute(
        "SELECT name, description, value_type, allowed_values_json, category FROM flag_definitions"
    ).fetchall()
    return {
        row["name"]: FlagDefinition(
            name=row["name"],
            description=row["description"],
            value_type=row["value_type"],
            allowed_values=json.loads(row["allowed_values_json"]),
            category=row["category"],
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
            if isinstance(val, dict) and "value" in val:
                normalized.append((clean_name, val["value"], str(val.get("note", ""))))
            else:
                normalized.append((clean_name, val, ""))
    else:
        raise ValidationError(f"flags must be a list or dict, got {type(raw_flags).__name__}")
    return normalized


def validate_and_ensure_flag(
    conn: sqlite3.Connection,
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
            """
            INSERT INTO flag_definitions (name, description, value_type, allowed_values_json, category, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (fl.name, fl.description, fl.value_type, "[]", fl.category, now),
        )
        flag_map[flag_name] = fl
        defined_now = 1

    if fl.value_type == "enum" and str(value) not in fl.allowed_values:
        raise ValidationError(
            f"Invalid value {value!r} for enum flag {flag_name!r}; allowed={fl.allowed_values}"
        )
    return defined_now


def append_revision(
    conn: sqlite3.Connection,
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
        """
        INSERT INTO unit_revisions (unit_id, field, old_value, new_value, reason, agent_id, role, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (unit_id, field, old_value, new_value, reason, agent_id, role, created_at),
    )


def json_extract_filter(column: str, attr_filters: dict[str, Any] | None) -> tuple[list[str], list[Any]]:
    """Build SQL WHERE clauses and params for attribute JSON equality filters."""
    if not attr_filters:
        return [], []
    clauses: list[str] = []
    params: list[Any] = []
    for key, val in attr_filters.items():
        clean_key = str(key).replace('"', '\\"')
        path_expr = f'$."{clean_key}"'
        if val is None:
            clauses.append(f"json_type({column}, ?) = 'null'")
            params.append(path_expr)
        elif isinstance(val, bool):
            clauses.append(f"json_extract({column}, ?) = ?")
            params.extend([path_expr, 1 if val else 0])
        elif isinstance(val, (dict, list)):
            clauses.append(f"json_extract({column}, ?) = json(?)")
            params.extend([path_expr, json.dumps(val, ensure_ascii=False)])
        else:
            clauses.append(f"json_extract({column}, ?) = ?")
            params.extend([path_expr, val])
    return clauses, params
