"""Workspace discovery, ProjectContext handle, and project initialization."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Connection, Engine
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sarcinator.config.defaults import (
    CONFIG_FILENAME,
    DB_FILENAME,
    DEFAULT_FLAGS,
    DEFAULT_ROLES,
    STATE_DIRNAME,
    get_workflow_preset,
)
from sarcinator.config.toml_io import dump_config_toml, load_config
from sarcinator.db import create_db_engine, migrate, transaction
from sarcinator.db.tables import attr_definitions, flag_definitions, project_meta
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
    _engine: Engine | None = field(default=None, init=False, repr=False, compare=False)
    _config_sig: tuple[int, int] = field(default=(0, -1), init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        cfg_path = self.root / CONFIG_FILENAME
        if cfg_path.is_file():
            st = cfg_path.stat()
            self._config_sig = (st.st_mtime_ns, st.st_size)

    def refresh_config(self) -> ProjectConfig:
        """Reload sarcinator.toml if it changed on disk since open/last refresh."""
        cfg_path = self.root / CONFIG_FILENAME
        if cfg_path.is_file():
            st = cfg_path.stat()
            sig = (st.st_mtime_ns, st.st_size)
            if sig != self._config_sig:
                self.config = load_config(self.root)
                self._config_sig = sig
        return self.config

    @classmethod
    def open(cls, start: Path | str | None = None) -> ProjectContext:
        """Discover and open an existing Sarcinator workspace."""
        root = find_project_root(start)
        config = load_config(root)
        db_path = root / STATE_DIRNAME / DB_FILENAME
        if not db_path.is_file():
            raise ProjectNotFoundError(f"Missing database at {db_path}")
        return cls(root=root, config=config, db_path=db_path)

    def engine(self) -> Engine:
        """Return the SQLAlchemy Engine for this workspace."""
        if self._engine is None:
            self._engine = create_db_engine(self.db_path)
        return self._engine

    def connect(self) -> Connection:
        """Open a configured SQLAlchemy Connection to this project's database."""
        conn = self.engine().connect()
        migrate(conn)
        return conn

    def close(self) -> None:
        """Dispose the cached SQLAlchemy Engine and release DB connections."""
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None


def _merge_flag_defs(extra_flags: list[FlagDefinition] | None) -> list[FlagDefinition]:
    by_name: dict[str, FlagDefinition] = {f.name: f for f in DEFAULT_FLAGS}
    if extra_flags:
        for fl in extra_flags:
            if not fl.name or not fl.name.strip():
                raise ValidationError("Flag name cannot be empty")
            by_name[fl.name.strip()] = fl
    return list(by_name.values())


def _normalize_str_list(val: str | list[str] | None) -> list[str]:
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    return [str(k).strip() for k in (val or []) if str(k).strip()]


def init_project(
    root: Path | str,
    source_lang: str,
    target_lang: str,
    *,
    project_name: str = "",
    workflow: str = "translation",
    extra_flags: list[FlagDefinition] | None = None,
    extra_attrs: list[AttrDefinition] | None = None,
    analysis_fields: str | list[str] | None = None,
    export_mode: str = "on_write",
    include_notes_in_target: bool = False,
    include_flag_notes_in_target: bool = False,
    include_flag_notes_in_bilingual: bool = False,
    include_analysis_in_target: bool | None = None,
    parallel_dir: str = "",
    target_unit_label_attr: str = "",
    target_summary_kinds: str | list[str] | None = None,
    inline_target_summary_kinds: str | list[str] | None = None,
    target_summary_links: bool = False,
    target_section_heading_kinds: str | list[str] | None = None,
    target_section_breaks: bool = False,
    target_heading_attr: str = "",
    target_break_flag: str = "",
    target_toc: bool = False,
    target_toc_collapsible: bool = False,
    target_toc_title: str = "Contents",
    target_combined_file: str = "",
    overwrite: bool = False,
) -> ProjectContext:
    """Initialize a new Sarcinator project in root."""
    if not source_lang.strip() or not target_lang.strip():
        raise ValidationError("source_lang and target_lang must be non-empty")
    if export_mode not in ("on_write", "manual"):
        raise ValidationError(f"Invalid export_mode: {export_mode!r}")
    clean_workflow = (workflow or "translation").strip().lower()
    get_workflow_preset(clean_workflow)
    resolved_include_analysis = (
        (clean_workflow == "analysis")
        if include_analysis_in_target is None
        else bool(include_analysis_in_target)
    )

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
        workflow=clean_workflow,
        export=ExportConfig(
            mode=export_mode,
            include_notes_in_target=include_notes_in_target,
            include_flag_notes_in_target=include_flag_notes_in_target,
            include_flag_notes_in_bilingual=include_flag_notes_in_bilingual,
            include_analysis_in_target=resolved_include_analysis,
            parallel_dir=parallel_dir.strip(),
            target_unit_label_attr=target_unit_label_attr.strip(),
            target_summary_kinds=_normalize_str_list(target_summary_kinds),
            inline_target_summary_kinds=_normalize_str_list(inline_target_summary_kinds),
            target_summary_links=target_summary_links,
            target_section_heading_kinds=_normalize_str_list(target_section_heading_kinds),
            target_section_breaks=target_section_breaks,
            target_heading_attr=target_heading_attr.strip(),
            target_break_flag=target_break_flag.strip(),
            target_toc=target_toc,
            target_toc_collapsible=target_toc_collapsible,
            target_toc_title=target_toc_title.strip() if target_toc_title is not None else "Contents",
            target_combined_file=target_combined_file.strip(),
        ),
        roles={k: list(v) for k, v in DEFAULT_ROLES.items()},
        flags=flags,
        attributes=attrs,
        analysis_fields=_normalize_str_list(analysis_fields),
    )

    (project_root / config.export.output_dir).mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(dump_config_toml(config), encoding="utf-8")

    ctx = ProjectContext(root=project_root, config=config, db_path=db_path)
    with ctx.connect() as conn:
        now = _utc_now()
        with transaction(conn):
            meta = {
                "project_name": config.project_name,
                "source_lang": config.source_lang,
                "target_lang": config.target_lang,
            }
            for key, val in meta.items():
                stmt = sqlite_insert(project_meta).values(
                    key=key,
                    value_json=json.dumps(val, ensure_ascii=False),
                    updated_at=now,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=[project_meta.c.key],
                    set_={
                        "value_json": stmt.excluded.value_json,
                        "updated_at": stmt.excluded.updated_at,
                    },
                )
                conn.execute(stmt)

            for fl in flags:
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

            for attr in attrs:
                stmt = sqlite_insert(attr_definitions).values(
                    name=attr.name,
                    target_kind=attr.target_kind,
                    value_type=attr.value_type,
                    description=attr.description,
                    default_json=(
                        None
                        if attr.default is None
                        else json.dumps(attr.default, ensure_ascii=False)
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

    return ctx
