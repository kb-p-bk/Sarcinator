"""Project configuration, workspace discovery, and initialization."""

from __future__ import annotations

import json
import sqlite3
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sarcinator.db import migrate, open_db, transaction
from sarcinator.errors import (
    ProjectAlreadyExistsError,
    ProjectNotFoundError,
    ValidationError,
)
from sarcinator.models import AttrDefinition, ExportConfig, FlagDefinition, ProjectConfig

CONFIG_FILENAME = "sarcinator.toml"
STATE_DIRNAME = ".sarcinator"
DB_FILENAME = "sarcinator.db"

DEFAULT_ROLES: dict[str, list[str]] = {
    "admin": ["*"],
    "lookahead": [
        "units:read_source",
        "summaries:read",
        "summaries:write",
        "entities:read",
        "entities:write",
        "glossary:read",
    ],
    "glossary_curator": [
        "units:read_source",
        "units:read_target",
        "glossary:read",
        "glossary:write",
        "entities:read",
        "entities:write",
    ],
    "translator": [
        "units:read_source",
        "units:read_target",
        "units:write_draft",
        "units:flag:*",
        "units:attr",
        "summaries:read",
        "entities:read",
        "glossary:read",
        "glossary:write",
    ],
    "editor": [
        "units:read_source",
        "units:read_target",
        "units:write_draft",
        "units:write_final",
        "units:flag:*",
        "units:attr",
        "summaries:read",
        "summaries:write",
        "entities:read",
        "entities:write",
        "glossary:read",
        "glossary:write",
        "glossary:lock",
        "export:run",
    ],
}

DEFAULT_FLAGS: list[FlagDefinition] = [
    FlagDefinition(
        name="translated",
        description="Unit has a target translation",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="reviewed",
        description="Unit has been reviewed by an editor",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="locked",
        description="Unit is finalized and protected from draft overwrites",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="needs_revisit",
        description="Unit marked for later inspection or revision",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="uncertain_term",
        description="Terminology or proper noun needs verification",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="honorific_check",
        description="Honorifics, pronouns, or speech register need review",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="style_polish",
        description="Prose flow or voice needs polishing",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="continuity_check",
        description="Cross-chapter continuity check requested",
        value_type="bool",
        category="attention",
    ),
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def _toml_key(key: str) -> str:
    if key.isidentifier() or all(c.isalnum() or c in "-_" for c in key):
        return key
    return _toml_str(key)


def dump_config_toml(config: ProjectConfig) -> str:
    """Serialize a ProjectConfig to TOML."""
    lines: list[str] = [
        "[project]",
        f"name = {_toml_str(config.project_name)}",
        f"source_lang = {_toml_str(config.source_lang)}",
        f"target_lang = {_toml_str(config.target_lang)}",
        "",
        "[export]",
        f"mode = {_toml_str(config.export.mode)}",
        f"formats = {_toml_list(config.export.formats)}",
        f"output_dir = {_toml_str(config.export.output_dir)}",
        "",
        "[roles]",
    ]
    for role_name, perms in config.roles.items():
        lines.append(f"{_toml_key(role_name)} = {_toml_list(perms)}")

    if config.flags:
        for fl in config.flags:
            lines.extend(
                [
                    "",
                    "[[flags]]",
                    f"name = {_toml_str(fl.name)}",
                    f"description = {_toml_str(fl.description)}",
                    f"value_type = {_toml_str(fl.value_type)}",
                    f"category = {_toml_str(fl.category)}",
                ]
            )
            if fl.allowed_values:
                lines.append(f"allowed_values = {_toml_list(fl.allowed_values)}")

    if config.attributes:
        for attr in config.attributes:
            lines.extend(
                [
                    "",
                    "[[attributes]]",
                    f"name = {_toml_str(attr.name)}",
                    f"target_kind = {_toml_str(attr.target_kind)}",
                    f"value_type = {_toml_str(attr.value_type)}",
                    f"description = {_toml_str(attr.description)}",
                ]
            )
            if attr.default is not None:
                lines.append(f"default = {json.dumps(attr.default, ensure_ascii=False)}")

    lines.append("")
    return "\n".join(lines)


def load_config(project_root: Path | str) -> ProjectConfig:
    """Load sarcinator.toml from project_root."""
    root = Path(project_root).resolve()
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        raise ProjectNotFoundError(f"Missing {CONFIG_FILENAME} in {root}")

    with cfg_path.open("rb") as f:
        raw: dict[str, Any] = tomllib.load(f)

    proj = raw.get("project", {})
    exp_raw = raw.get("export", {})
    export_cfg = ExportConfig(
        mode=str(exp_raw.get("mode", "on_write")),
        formats=list(exp_raw.get("formats", ["md_target", "md_bilingual", "json"])),
        output_dir=str(exp_raw.get("output_dir", "exports")),
    )

    roles_raw = raw.get("roles", {})
    roles = {str(k): [str(p) for p in v] for k, v in roles_raw.items()} or {
        k: list(v) for k, v in DEFAULT_ROLES.items()
    }

    flags = [
        FlagDefinition(
            name=str(item["name"]),
            description=str(item.get("description", "")),
            value_type=str(item.get("value_type", "bool")),
            allowed_values=[str(v) for v in item.get("allowed_values", [])],
            category=str(item.get("category", "custom")),
        )
        for item in raw.get("flags", [])
    ]

    attrs = [
        AttrDefinition(
            name=str(item["name"]),
            target_kind=str(item.get("target_kind", "unit")),
            value_type=str(item.get("value_type", "string")),
            description=str(item.get("description", "")),
            default=item.get("default"),
        )
        for item in raw.get("attributes", [])
    ]

    return ProjectConfig(
        source_lang=str(proj.get("source_lang", "")),
        target_lang=str(proj.get("target_lang", "")),
        project_name=str(proj.get("name", "")),
        export=export_cfg,
        roles=roles,
        flags=flags,
        attributes=attrs,
    )


def find_project_root(start: Path | str | None = None) -> Path:
    """Locate the nearest ancestor directory containing a Sarcinator project."""
    cur = Path(start or Path.cwd()).resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / CONFIG_FILENAME).is_file() or (
            candidate / STATE_DIRNAME / DB_FILENAME
        ).is_file():
            return candidate
    raise ProjectNotFoundError(
        f"No Sarcinator project found at or above {cur}"
    )


@dataclass(slots=True)
class ProjectContext:
    """Open handle to a Sarcinator workspace."""

    root: Path
    config: ProjectConfig
    db_path: Path

    @classmethod
    def open(cls, start: Path | str | None = None) -> ProjectContext:
        """Discover and open an existing Sarcinator workspace."""
        root = find_project_root(start)
        config = load_config(root)
        db_path = root / STATE_DIRNAME / DB_FILENAME
        if not db_path.is_file():
            raise ProjectNotFoundError(f"Missing database at {db_path}")
        return cls(root=root, config=config, db_path=db_path)

    def connect(self) -> sqlite3.Connection:
        """Open a configured SQLite connection to this project's database."""
        conn = open_db(self.db_path)
        migrate(conn)
        return conn


def _merge_flag_defs(extra_flags: list[FlagDefinition] | None) -> list[FlagDefinition]:
    by_name: dict[str, FlagDefinition] = {f.name: f for f in DEFAULT_FLAGS}
    if extra_flags:
        for fl in extra_flags:
            if not fl.name or not fl.name.strip():
                raise ValidationError("Flag name cannot be empty")
            by_name[fl.name.strip()] = fl
    return list(by_name.values())


def init_project(
    root: Path | str,
    source_lang: str,
    target_lang: str,
    *,
    project_name: str = "",
    extra_flags: list[FlagDefinition] | None = None,
    extra_attrs: list[AttrDefinition] | None = None,
    export_mode: str = "on_write",
    overwrite: bool = False,
) -> ProjectContext:
    """Initialize a new Sarcinator project in root."""
    if not source_lang.strip() or not target_lang.strip():
        raise ValidationError("source_lang and target_lang must be non-empty")
    if export_mode not in ("on_write", "manual"):
        raise ValidationError(f"Invalid export_mode: {export_mode!r}")

    project_root = Path(root).resolve()
    state_dir = project_root / STATE_DIRNAME
    db_path = state_dir / DB_FILENAME
    cfg_path = project_root / CONFIG_FILENAME

    if not overwrite and (cfg_path.exists() or db_path.exists()):
        raise ProjectAlreadyExistsError(
            f"Sarcinator project already exists in {project_root}"
        )

    project_root.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    flags = _merge_flag_defs(extra_flags)
    attrs = list(extra_attrs or [])
    config = ProjectConfig(
        source_lang=source_lang.strip(),
        target_lang=target_lang.strip(),
        project_name=project_name.strip() or project_root.name,
        export=ExportConfig(mode=export_mode),
        roles={k: list(v) for k, v in DEFAULT_ROLES.items()},
        flags=flags,
        attributes=attrs,
    )

    (project_root / config.export.output_dir).mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(dump_config_toml(config), encoding="utf-8")

    conn = open_db(db_path)
    try:
        migrate(conn)
        now = _utc_now()
        with transaction(conn):
            meta = {
                "project_name": config.project_name,
                "source_lang": config.source_lang,
                "target_lang": config.target_lang,
            }
            for key, val in meta.items():
                conn.execute(
                    """
                    INSERT INTO project_meta (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (key, json.dumps(val, ensure_ascii=False), now),
                )

            for fl in flags:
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

            for attr in attrs:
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
    finally:
        conn.close()

    return ProjectContext(root=project_root, config=config, db_path=db_path)
