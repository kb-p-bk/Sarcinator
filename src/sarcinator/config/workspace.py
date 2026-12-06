"""Workspace discovery, ProjectContext handle, and project initialization."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sarcinator.config.defaults import (
    CONFIG_FILENAME,
    DB_FILENAME,
    DEFAULT_FLAGS,
    DEFAULT_ROLES,
    STATE_DIRNAME,
)
from sarcinator.config.toml_io import dump_config_toml, load_config
from sarcinator.db import migrate, open_db, transaction
from sarcinator.errors import (
    ProjectAlreadyExistsError,
    ProjectNotFoundError,
    ValidationError,
)
from sarcinator.models import AttrDefinition, ExportConfig, FlagDefinition, ProjectConfig


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    raise ProjectNotFoundError(f"No Sarcinator project found at or above {cur}")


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
