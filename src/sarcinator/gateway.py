"""Policy-enforced, auto-exporting service gateway shared by CLI, MCP, and runners."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields, is_dataclass
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import Connection, func, select

from sarcinator.config import ProjectContext, init_project
from sarcinator.config.defaults import get_workflow_preset
from sarcinator.db.tables import entities, glossary_terms, summaries, unit_flags, units
from sarcinator.errors import PermissionDeniedError, ProjectNotFoundError, ValidationError
from sarcinator.export import ExportProjector
from sarcinator.ingest import md_file_to_bundles, txt_file_to_bundles
from sarcinator.models import AttrDefinition, FlagDefinition
from sarcinator.policy import RolePolicy
from sarcinator.services import (
    add_entity_state,
    count_search_units,
    count_units,
    define_attr,
    define_flag,
    delete_summary,
    get_entity,
    get_recent_revisions,
    get_scope,
    get_summary,
    get_term,
    get_unit,
    get_unit_history,
    get_unit_window,
    import_bundle,
    import_json_file,
    import_jsonl,
    index_embeddings,
    list_attrs,
    list_entities,
    list_entity_states,
    list_flags,
    list_scopes,
    list_summaries,
    list_terms,
    list_units,
    lock_term,
    next_unit,
    put_entity,
    put_summary,
    put_term,
    put_terms_batch,
    put_unit,
    put_units_batch,
    revert_unit,
    scan_terms,
    search_glossary,
    search_semantic,
    search_summaries,
    search_units,
    set_unit_attrs,
    set_unit_flags,
    upsert_scope,
)
from sarcinator.services._shared import (
    TERM_BATCH_ALLOWED_KEYS,
    TERM_BATCH_KEY_HINTS,
    UNIT_BATCH_ALLOWED_KEYS,
    UNIT_BATCH_KEY_HINTS,
    normalize_unit_flags,
    validate_batch_item_keys,
)
from sarcinator.services.units import TERMINAL_PROGRESS_FLAGS, _UNSET


def to_plain(obj: Any) -> Any:
    """Recursively convert dataclasses, Paths, and containers into JSON-serializable values."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_plain(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def _compact_flags(flags: dict[str, Any]) -> list[Any]:
    out: list[Any] = []
    for fname, fobj in flags.items():
        val = fobj.get("value", True)
        note = str(fobj.get("note") or "")
        if note and val is True:
            out.append({fname: note})
        elif note or val is not True:
            entry: dict[str, Any] = {"value": val}
            if note:
                entry["note"] = note
            out.append({fname: entry})
        else:
            out.append(fname)
    return out


def _compact_unit(
    u_plain: dict[str, Any], *, ack_only: bool = False, include_text: bool = True
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": u_plain["id"],
        "seq": u_plain["seq"],
        "status": u_plain["status"],
        "flags": _compact_flags(u_plain.get("flags") or {}),
    }
    if ack_only:
        return out
    if include_text:
        out["source_text"] = u_plain["source_text"]
        if u_plain.get("target_text"):
            out["target_text"] = u_plain["target_text"]
        if u_plain.get("notes"):
            out["notes"] = u_plain["notes"]
        if u_plain.get("analysis"):
            out["analysis"] = u_plain["analysis"]
    if u_plain.get("attributes"):
        out["attributes"] = u_plain["attributes"]
    return out


def _project_unit_fields(u_plain: dict[str, Any], fields: list[str] | None) -> dict[str, Any]:
    if not fields:
        return u_plain
    return {k: u_plain[k] for k in fields if k in u_plain}


def _truncate_unit_text(u_plain: dict[str, Any], max_text_chars: int | None) -> dict[str, Any]:
    if max_text_chars is None or int(max_text_chars) <= 0:
        return u_plain
    limit = int(max_text_chars)
    out = dict(u_plain)
    for key in ("source_text", "target_text", "notes"):
        val = out.get(key)
        if isinstance(val, str) and len(val) > limit:
            suffix = "..." if limit > 3 else ""
            out[key] = val[: limit - len(suffix)] + suffix
    return out


def _apply_unit_budget(
    items: list[dict[str, Any]],
    *,
    max_chars: int | None,
    compact: bool,
) -> tuple[list[dict[str, Any]], bool]:
    if not items or max_chars is None or int(max_chars) <= 0:
        return items, False
    budget = int(max_chars)
    used = 120  # Reserve room for pagination wrapper JSON keys
    kept: list[dict[str, Any]] = []
    dumps_kwargs: dict[str, Any] = {"separators": (",", ":")} if compact else {"indent": 2}
    for item in items:
        item_len = len(json.dumps(item, ensure_ascii=False, **dumps_kwargs)) + (1 if kept else 0)
        if kept and used + item_len > budget:
            return kept, True
        kept.append(item)
        used += item_len
    return kept, False


def _shape_and_paginate_units(
    units_raw: list[Any],
    *,
    compact: bool,
    fields: list[str] | None,
    max_text_chars: int | None,
    max_chars: int | None,
    paginated: bool,
    limit: int,
    offset: int,
    total_fn: Any,
) -> list[dict[str, Any]] | dict[str, Any]:
    units_out = to_plain(units_raw)
    if compact:
        units_out = [_compact_unit(u) for u in units_out]
    if max_text_chars is not None and int(max_text_chars) > 0:
        units_out = [_truncate_unit_text(u, int(max_text_chars)) for u in units_out]
    if fields:
        units_out = [_project_unit_fields(u, fields) for u in units_out]
    units_out, truncated_by_budget = _apply_unit_budget(
        units_out, max_chars=max_chars, compact=compact
    )
    if not paginated:
        return units_out
    total = int(total_fn())
    has_more = (int(offset) + len(units_out)) < total
    payload: dict[str, Any] = {
        "items": units_out,
        "returned": len(units_out),
        "total_matching": total,
        "limit": int(limit),
        "offset": int(offset),
        "has_more": has_more,
    }
    if has_more:
        payload["next_offset"] = int(offset) + len(units_out)
    if truncated_by_budget:
        payload["truncated_by_budget"] = True
    return payload


def _compact_term(t_plain: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": t_plain["id"],
        "source_term": t_plain["source_term"],
        "target_term": t_plain["target_term"],
    }
    if t_plain.get("aliases"):
        out["aliases"] = t_plain["aliases"]
    if t_plain.get("category") and t_plain["category"] != "general":
        out["category"] = t_plain["category"]
    if t_plain.get("usage_notes"):
        out["usage_notes"] = t_plain["usage_notes"]
    if t_plain.get("locked"):
        out["locked"] = True
    if t_plain.get("case_sensitive"):
        out["case_sensitive"] = True
    if t_plain.get("scope_id"):
        out["scope_id"] = t_plain["scope_id"]
    return out


def _compact_summary(s_plain: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": s_plain["id"],
        "kind": s_plain["kind"],
        "title": s_plain["title"],
        "content": s_plain["content"],
    }
    for key in ("scope_id", "start_unit_id", "end_unit_id"):
        if s_plain.get(key):
            out[key] = s_plain[key]
    return out


def _compact_scan_term(hit: dict[str, Any]) -> dict[str, Any]:
    t_plain = hit["term"]
    out: dict[str, Any] = {
        "id": t_plain["id"],
        "source_term": t_plain["source_term"],
        "target_term": t_plain["target_term"],
    }
    if t_plain.get("category") and t_plain["category"] != "general":
        out["category"] = t_plain["category"]
    if t_plain.get("usage_notes"):
        out["usage_notes"] = t_plain["usage_notes"]
    out["matched_forms"] = hit["matched_forms"]
    out["count"] = hit["count"]
    return out


def _compact_scan_entity(hit: dict[str, Any]) -> dict[str, Any]:
    e_plain = hit["entity"]
    out: dict[str, Any] = {
        "id": e_plain["id"],
        "canonical_name": e_plain["canonical_name"],
        "target_name": e_plain["target_name"],
        "kind": e_plain["kind"],
    }
    if e_plain.get("voice_notes"):
        out["voice_notes"] = e_plain["voice_notes"]
    out["matched_forms"] = hit["matched_forms"]
    out["count"] = hit["count"]
    return out


class WorkbenchGateway:
    """Unified capability gateway enforcing RolePolicy and incremental auto-export."""

    def __init__(
        self,
        ctx: ProjectContext | None = None,
        *,
        role: str = "admin",
        agent_id: str = "user",
    ) -> None:
        self._requested_role = role
        self._ctx: ProjectContext | None = None
        self.projector: ExportProjector | None = None
        self.agent_id = agent_id.strip() or "user"
        self.policy = RolePolicy.from_default_roles(role=role)
        if ctx is not None:
            self.ctx = ctx

    @property
    def current_ctx(self) -> ProjectContext | None:
        """Return the currently bound ProjectContext, or None if unbound."""
        return self._ctx

    @property
    def ctx(self) -> ProjectContext:
        """Return the active ProjectContext or raise ProjectNotFoundError if unbound."""
        if self._ctx is None:
            raise ProjectNotFoundError(
                "No active Sarcinator project. Pass --project, open a workspace with "
                "sarcinator.toml, or call project_open(path) / project_init(path, source_lang, target_lang)."
            )
        return self._ctx

    @ctx.setter
    def ctx(self, value: ProjectContext | None) -> None:
        self._ctx = value
        if value is None:
            self.projector = None
            self.policy = RolePolicy.from_default_roles(role=self._requested_role)
        else:
            self.projector = ExportProjector(value)
            self.policy = RolePolicy.from_config(value.config, role=self._requested_role)

    def _require_ctx(self, project_root: str | None = None) -> ProjectContext:
        ctx = self.ctx
        if project_root is not None and str(project_root).strip():
            expected = Path(project_root).expanduser().resolve()
            if expected != ctx.root:
                raise ValidationError(
                    f"Active project root mismatch: expected {str(expected)!r}, "
                    f"active project is {str(ctx.root)!r}. Call project_open({str(expected)!r}) first."
                )
        return ctx

    @contextmanager
    def _conn(self, *, project_root: str | None = None) -> Iterator[Connection]:
        ctx = self._require_ctx(project_root)
        conn = ctx.connect()
        try:
            yield conn
        finally:
            conn.close()

    def _check_flag_permissions(
        self,
        set_flags: Any = None,
        clear_flags: list[str] | None = None,
    ) -> None:
        for fname, _, _ in normalize_unit_flags(set_flags):
            if not self.policy.can_set_flag(fname):
                raise PermissionDeniedError(
                    f"Role {self.policy.role!r} cannot set flag {fname!r}"
                )
        for fname in clear_flags or []:
            if not self.policy.can_set_flag(fname):
                raise PermissionDeniedError(
                    f"Role {self.policy.role!r} cannot clear flag {fname!r}"
                )

    def _collect_counts(self, conn: Connection, *, scope: str | None = None) -> dict[str, Any]:
        scope_list_all = list_scopes(conn)
        if scope is not None:
            target_scope = get_scope(conn, scope)
            total_units = int(
                conn.execute(
                    select(func.count())
                    .select_from(units)
                    .where(units.c.scope_id == target_scope.id)
                ).scalar_one()
            )
            status_rows = conn.execute(
                select(units.c.status, func.count().label("cnt"))
                .where(units.c.scope_id == target_scope.id)
                .group_by(units.c.status)
                .order_by(units.c.status)
            ).mappings().fetchall()
            flag_rows = conn.execute(
                select(unit_flags.c.flag_name, func.count().label("cnt"))
                .join(units, units.c.id == unit_flags.c.unit_id)
                .where(units.c.scope_id == target_scope.id)
                .group_by(unit_flags.c.flag_name)
                .order_by(unit_flags.c.flag_name)
            ).mappings().fetchall()
        else:
            total_units = int(conn.execute(select(func.count()).select_from(units)).scalar_one())
            status_rows = conn.execute(
                select(units.c.status, func.count().label("cnt"))
                .group_by(units.c.status)
                .order_by(units.c.status)
            ).mappings().fetchall()
            flag_rows = conn.execute(
                select(unit_flags.c.flag_name, func.count().label("cnt"))
                .group_by(unit_flags.c.flag_name)
                .order_by(unit_flags.c.flag_name)
            ).mappings().fetchall()

        summary_count = int(conn.execute(select(func.count()).select_from(summaries)).scalar_one())
        entity_count = int(conn.execute(select(func.count()).select_from(entities)).scalar_one())
        term_count = int(
            conn.execute(select(func.count()).select_from(glossary_terms)).scalar_one()
        )
        return {
            "scopes": len(scope_list_all),
            "units": total_units,
            "by_status": {str(r["status"]): int(r["cnt"]) for r in status_rows},
            "by_flag": {str(r["flag_name"]): int(r["cnt"]) for r in flag_rows},
            "summaries": summary_count,
            "entities": entity_count,
            "glossary_terms": term_count,
        }

    def _redact_revisions(self, revs: list[Any]) -> list[dict[str, Any]]:
        plain = to_plain(revs)
        if self.policy.can_read_target():
            return plain
        for item in plain:
            if item.get("field") in ("target_text", "notes", "analysis_json"):
                item["old_value"] = None
                item["new_value"] = None
        return plain

    def project_open(self, path: str = ".") -> dict[str, Any]:
        """Bind or switch this gateway to the Sarcinator project at or above `path`."""
        self.policy.require_tool("project.open")
        new_ctx = ProjectContext.open(Path(path).expanduser())
        # Verify role exists in target project before disposing the active context
        RolePolicy.from_config(new_ctx.config, role=self._requested_role)
        prev_ctx = self._ctx
        if prev_ctx is not None and prev_ctx is not new_ctx:
            prev_ctx.close()
        self.ctx = new_ctx
        return self.project_info()

    def project_init(
        self,
        path: str,
        source_lang: str,
        target_lang: str,
        *,
        project_name: str = "",
        workflow: str = "translation",
        analysis_fields: list[str] | str | None = None,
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
        flags: list[FlagDefinition | dict[str, Any] | str] | None = None,
        attributes: list[AttrDefinition | dict[str, Any] | str] | None = None,
        overwrite: bool = False,
        activate: bool = True,
    ) -> dict[str, Any]:
        """Initialize a new Sarcinator workspace and optionally bind this gateway to it."""
        self.policy.require_tool("project.init")
        parsed_flags: list[FlagDefinition] = []
        for item in flags or []:
            if isinstance(item, FlagDefinition):
                parsed_flags.append(item)
            elif isinstance(item, dict):
                parsed_flags.append(FlagDefinition(**item))
            elif isinstance(item, str):
                parts = item.split(":", 1)
                parsed_flags.append(
                    FlagDefinition(
                        name=parts[0].strip(),
                        description=parts[1].strip() if len(parts) > 1 else "",
                        category="custom",
                    )
                )
            else:
                raise ValidationError(f"Invalid flag spec: {item!r}")

        parsed_attrs: list[AttrDefinition] = []
        for item in attributes or []:
            if isinstance(item, AttrDefinition):
                parsed_attrs.append(item)
            elif isinstance(item, dict):
                parsed_attrs.append(AttrDefinition(**item))
            elif isinstance(item, str):
                parts = item.split(":", 2)
                parsed_attrs.append(
                    AttrDefinition(
                        name=parts[0].strip(),
                        value_type=parts[1].strip() if len(parts) > 1 and parts[1].strip() else "string",
                        default=parts[2].strip() if len(parts) > 2 else None,
                    )
                )
            else:
                raise ValidationError(f"Invalid attribute spec: {item!r}")

        new_ctx = init_project(
            Path(path).expanduser(),
            source_lang=source_lang,
            target_lang=target_lang,
            project_name=project_name,
            workflow=workflow,
            extra_flags=parsed_flags or None,
            extra_attrs=parsed_attrs or None,
            analysis_fields=analysis_fields,
            export_mode=export_mode,
            include_notes_in_target=include_notes_in_target,
            include_flag_notes_in_target=include_flag_notes_in_target,
            include_flag_notes_in_bilingual=include_flag_notes_in_bilingual,
            include_analysis_in_target=include_analysis_in_target,
            parallel_dir=parallel_dir,
            target_unit_label_attr=target_unit_label_attr,
            target_summary_kinds=target_summary_kinds,
            inline_target_summary_kinds=inline_target_summary_kinds,
            target_summary_links=target_summary_links,
            target_section_heading_kinds=target_section_heading_kinds,
            target_section_breaks=target_section_breaks,
            target_heading_attr=target_heading_attr,
            target_break_flag=target_break_flag,
            target_toc=target_toc,
            target_toc_collapsible=target_toc_collapsible,
            target_toc_title=target_toc_title,
            target_combined_file=target_combined_file,
            overwrite=overwrite,
        )
        if activate:
            prev_ctx = self._ctx
            if prev_ctx is not None and prev_ctx is not new_ctx:
                prev_ctx.close()
            self.ctx = new_ctx
            info = self.project_info()
            return {"initialized": str(new_ctx.root), "active": True, **info}
        new_ctx.close()
        return {
            "initialized": str(new_ctx.root),
            "active": False,
            "project": {
                "root": str(new_ctx.root),
                "name": new_ctx.config.project_name,
                "source_lang": new_ctx.config.source_lang,
                "target_lang": new_ctx.config.target_lang,
                "export_mode": new_ctx.config.export.mode,
            },
        }

    def project_info(self, *, project_root: str | None = None) -> dict[str, Any]:
        self.policy.require_tool("project.info")
        role_block = {
            "name": self.policy.role,
            "permissions": list(self.policy.permissions),
            "allowed_tools": self.policy.allowed_tools(),
        }
        if self._ctx is None:
            if project_root is not None and str(project_root).strip():
                self._require_ctx(project_root)
            return {
                "project": None,
                "role": role_block,
                "counts": None,
                "flag_definitions": [],
                "attr_definitions": [],
            }
        ctx = self._require_ctx(project_root)
        ctx.refresh_config()
        with self._conn(project_root=project_root) as conn:
            flags = list_flags(conn)
            attrs = list_attrs(conn)
            counts = self._collect_counts(conn)
        return {
            "project": {
                "root": str(ctx.root),
                "name": ctx.config.project_name,
                "source_lang": ctx.config.source_lang,
                "target_lang": ctx.config.target_lang,
                "workflow": ctx.config.workflow,
                "analysis_fields": list(ctx.config.analysis_fields),
                "export_mode": ctx.config.export.mode,
                "export": {
                    "mode": ctx.config.export.mode,
                    "include_notes_in_target": ctx.config.export.include_notes_in_target,
                    "include_flag_notes_in_target": ctx.config.export.include_flag_notes_in_target,
                    "include_flag_notes_in_bilingual": ctx.config.export.include_flag_notes_in_bilingual,
                    "include_analysis_in_target": ctx.config.export.include_analysis_in_target,
                    "parallel_dir": ctx.config.export.parallel_dir,
                    "target_unit_label_attr": ctx.config.export.target_unit_label_attr,
                    "target_summary_kinds": list(ctx.config.export.target_summary_kinds),
                    "inline_target_summary_kinds": list(ctx.config.export.inline_target_summary_kinds),
                    "target_summary_links": ctx.config.export.target_summary_links,
                    "target_section_heading_kinds": list(ctx.config.export.target_section_heading_kinds),
                    "target_section_breaks": ctx.config.export.target_section_breaks,
                    "target_heading_attr": ctx.config.export.target_heading_attr,
                    "target_break_flag": ctx.config.export.target_break_flag,
                    "target_toc": ctx.config.export.target_toc,
                    "target_toc_collapsible": ctx.config.export.target_toc_collapsible,
                    "target_toc_title": ctx.config.export.target_toc_title,
                    "target_combined_file": ctx.config.export.target_combined_file,
                },
            },
            "role": role_block,
            "counts": counts,
            "flag_definitions": to_plain(flags),
            "attr_definitions": to_plain(attrs),
        }

    def flag_define(self, flag_def: dict[str, Any] | FlagDefinition) -> dict[str, Any]:
        self.policy.require_tool("flag.define")
        with self._conn() as conn:
            fl = define_flag(conn, flag_def)
            self.projector.maybe_auto_export(conn, project_meta=True)
            return to_plain(fl)

    def flag_list(self) -> list[dict[str, Any]]:
        self.policy.require_tool("flag.list")
        with self._conn() as conn:
            return to_plain(list_flags(conn))

    def attr_define(self, attr_def: dict[str, Any] | AttrDefinition) -> dict[str, Any]:
        self.policy.require_tool("attr.define")
        with self._conn() as conn:
            attr = define_attr(conn, attr_def)
            self.projector.maybe_auto_export(conn, project_meta=True)
            return to_plain(attr)

    def attr_list(self) -> list[dict[str, Any]]:
        self.policy.require_tool("attr.list")
        with self._conn() as conn:
            return to_plain(list_attrs(conn))

    def scope_upsert(self, scope_data: dict[str, Any]) -> dict[str, Any]:
        self.policy.require_tool("scope.upsert")
        with self._conn() as conn:
            scope = upsert_scope(conn, scope_data)
            self.projector.maybe_auto_export(conn, scope_ids=[scope.id], project_meta=True)
            return to_plain(scope)

    def scope_list(self) -> list[dict[str, Any]]:
        self.policy.require_tool("scope.list")
        with self._conn() as conn:
            return to_plain(list_scopes(conn))

    def unit_import(
        self,
        payload: dict[str, Any] | list[dict[str, Any]] | None = None,
        *,
        jsonl_text: str | None = None,
        file_path: Path | str | None = None,
        on_conflict: str = "error",
        overwrite_target: bool = False,
        auto_define_flags: bool = True,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("unit.import")
        with self._conn(project_root=project_root) as conn:
            default_status = get_workflow_preset(self.ctx.config.workflow)["initial_status"]
            if file_path is not None:
                res = import_json_file(
                    conn,
                    file_path,
                    on_conflict=on_conflict,
                    overwrite_target=overwrite_target,
                    auto_define_flags=auto_define_flags,
                    default_initial_status=default_status,
                    agent_id=self.agent_id,
                    role=self.policy.role,
                )
            elif jsonl_text is not None:
                res = import_jsonl(
                    conn,
                    jsonl_text,
                    on_conflict=on_conflict,
                    overwrite_target=overwrite_target,
                    auto_define_flags=auto_define_flags,
                    default_initial_status=default_status,
                    agent_id=self.agent_id,
                    role=self.policy.role,
                )
            elif payload is not None:
                res = import_bundle(
                    conn,
                    payload,
                    on_conflict=on_conflict,
                    overwrite_target=overwrite_target,
                    auto_define_flags=auto_define_flags,
                    default_initial_status=default_status,
                    agent_id=self.agent_id,
                    role=self.policy.role,
                )
            else:
                raise ValueError("Provide payload, jsonl_text, or file_path to unit_import")

            scope_ids: set[str] = set()
            if res.unit_ids:
                scope_rows = conn.execute(
                    select(units.c.scope_id).distinct().where(units.c.id.in_(res.unit_ids))
                ).scalars().all()
                scope_ids = {str(sid) for sid in scope_rows}
            elif res.scopes_created or res.scopes_updated:
                scope_ids = {s.id for s in list_scopes(conn)}
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, scope_ids=scope_ids, project_meta=True)
            return to_plain(res)

    def _resolve_project_file(self, ctx: ProjectContext, raw_path: Path | str) -> Path:
        fpath = Path(raw_path).expanduser()
        if not fpath.is_absolute() and not fpath.is_file():
            candidate = ctx.root / fpath
            if candidate.is_file():
                fpath = candidate
        if not fpath.is_file():
            raise ValidationError(f"Source file not found: {raw_path!r}")
        return fpath

    def _parse_source_to_bundles(
        self,
        fpath: Path,
        *,
        scope: str,
        title: str = "",
        file_format: str = "auto",
        mode: str = "paragraph",
        paragraph_break: str = "auto",
        min_chars: int | None = None,
        max_chars: int | None = None,
        split_headings: bool = False,
        heading_level: int = 1,
        chapter_pattern: str | None = None,
        unit_pattern: str | None = None,
        default_flags: list[str] | dict[str, Any] | None = None,
        default_attributes: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        fmt = file_format.strip().lower() or "auto"
        if fmt == "auto":
            fmt = "md" if fpath.suffix.lower() in (".md", ".markdown") else "txt"
        if fmt not in ("txt", "md"):
            raise ValidationError(f"Invalid file_format {file_format!r}; expected 'auto', 'txt', or 'md'")

        if fmt == "md":
            return md_file_to_bundles(
                fpath,
                scope_slug=scope,
                title=title,
                split_headings=split_headings,
                heading_level=heading_level,
                unit_mode=mode,
                paragraph_break=paragraph_break,
                min_chars=min_chars,
                max_chars=max_chars,
                unit_pattern=unit_pattern,
                default_flags=default_flags,
                default_attributes=default_attributes,
            )
        return txt_file_to_bundles(
            fpath,
            scope_slug=scope,
            title=title,
            unit_mode=mode,
            paragraph_break=paragraph_break,
            min_chars=min_chars,
            max_chars=max_chars,
            unit_pattern=unit_pattern,
            chapter_pattern=chapter_pattern,
            default_flags=default_flags,
            default_attributes=default_attributes,
        )

    def ingest_text(
        self,
        file_path: Path | str,
        scope: str,
        *,
        title: str = "",
        file_format: str = "auto",
        mode: str = "paragraph",
        paragraph_break: str = "auto",
        min_chars: int | None = None,
        max_chars: int | None = None,
        split_headings: bool = False,
        heading_level: int = 1,
        chapter_pattern: str | None = None,
        unit_pattern: str | None = None,
        default_flags: list[str] | dict[str, Any] | None = None,
        default_attributes: dict[str, Any] | None = None,
        on_conflict: str = "error",
        overwrite_target: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        """Parse a .txt/.md file into canonical bundles and import into the active project."""
        self.policy.require_tool("ingest.text")
        ctx = self._require_ctx(project_root)
        fpath = self._resolve_project_file(ctx, file_path)
        bundles = self._parse_source_to_bundles(
            fpath,
            scope=scope,
            title=title,
            file_format=file_format,
            mode=mode,
            paragraph_break=paragraph_break,
            min_chars=min_chars,
            max_chars=max_chars,
            split_headings=split_headings,
            heading_level=heading_level,
            chapter_pattern=chapter_pattern,
            unit_pattern=unit_pattern,
            default_flags=default_flags,
            default_attributes=default_attributes,
        )
        return self.unit_import(
            payload=bundles,
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            project_root=project_root,
        )

    def ingest_batch(
        self,
        *,
        paths: list[str] | None = None,
        glob_pattern: str | None = None,
        scope_mode: str = "per_file",
        scope: str | None = None,
        file_format: str = "auto",
        mode: str = "paragraph",
        paragraph_break: str = "auto",
        min_chars: int | None = None,
        max_chars: int | None = None,
        split_headings: bool = False,
        heading_level: int = 1,
        chapter_pattern: str | None = None,
        unit_pattern: str | None = None,
        default_flags: list[str] | dict[str, Any] | None = None,
        default_attributes: dict[str, Any] | None = None,
        on_conflict: str = "error",
        overwrite_target: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        """Parse and import multiple .txt/.md files in a single transaction and export."""
        self.policy.require_tool("ingest.batch")
        ctx = self._require_ctx(project_root)
        if scope_mode not in ("per_file", "single_scope"):
            raise ValidationError(
                f"Invalid scope_mode={scope_mode!r}; expected 'per_file' or 'single_scope'"
            )
        if scope_mode == "single_scope" and not (scope and scope.strip()):
            raise ValidationError("scope is required when scope_mode='single_scope'")

        resolved_files: list[Path] = []
        seen_paths: set[Path] = set()
        for raw_p in paths or []:
            fpath = self._resolve_project_file(ctx, raw_p).resolve()
            if fpath not in seen_paths:
                seen_paths.add(fpath)
                resolved_files.append(fpath)
        if glob_pattern and glob_pattern.strip():
            gpat = glob_pattern.strip()
            g_path = Path(gpat).expanduser()
            if g_path.is_absolute():
                matched = sorted(
                    p.resolve() for p in g_path.parent.glob(g_path.name) if p.is_file()
                )
            else:
                matched = sorted(p.resolve() for p in ctx.root.glob(gpat) if p.is_file())
            for fpath in matched:
                if fpath not in seen_paths:
                    seen_paths.add(fpath)
                    resolved_files.append(fpath)

        if not resolved_files:
            raise ValidationError("No source files matched paths/glob_pattern")

        all_bundles: list[dict[str, Any]] = []
        file_summaries: list[dict[str, Any]] = []
        if scope_mode == "per_file":
            prefix = f"{scope.strip()}_" if scope and scope.strip() else ""
            for idx, fpath in enumerate(resolved_files, start=1):
                clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", fpath.stem).strip("._") or f"file_{idx}"
                target_slug = f"{prefix}{clean_stem}"
                merged_attrs = {"source_file": fpath.name, **(default_attributes or {})}
                bundles = self._parse_source_to_bundles(
                    fpath,
                    scope=target_slug,
                    title=fpath.stem.replace("_", " ").strip(),
                    file_format=file_format,
                    mode=mode,
                    paragraph_break=paragraph_break,
                    min_chars=min_chars,
                    max_chars=max_chars,
                    split_headings=split_headings,
                    heading_level=heading_level,
                    chapter_pattern=chapter_pattern,
                    unit_pattern=unit_pattern,
                    default_flags=default_flags,
                    default_attributes=merged_attrs,
                )
                for b in bundles:
                    if len(bundles) == 1:
                        b["scope"]["seq"] = idx
                    all_bundles.append(b)
                file_summaries.append(
                    {
                        "file": str(fpath),
                        "scope": target_slug,
                        "units": sum(len(b.get("units", [])) for b in bundles),
                    }
                )
        else:
            assert scope is not None
            target_slug = scope.strip()
            combined_units: list[dict[str, Any]] = []
            combined_scope: dict[str, Any] | None = None
            seq_counter = 1
            for fpath in resolved_files:
                merged_attrs = {"source_file": fpath.name, **(default_attributes or {})}
                bundles = self._parse_source_to_bundles(
                    fpath,
                    scope=target_slug,
                    file_format=file_format,
                    mode=mode,
                    paragraph_break=paragraph_break,
                    min_chars=min_chars,
                    max_chars=max_chars,
                    split_headings=split_headings,
                    heading_level=heading_level,
                    chapter_pattern=chapter_pattern,
                    unit_pattern=unit_pattern,
                    default_flags=default_flags,
                    default_attributes=merged_attrs,
                )
                file_unit_count = 0
                for b in bundles:
                    if combined_scope is None:
                        combined_scope = dict(b["scope"])
                    for u in b.get("units", []):
                        u_copy = dict(u)
                        u_copy["seq"] = seq_counter
                        u_copy.pop("id", None)
                        seq_counter += 1
                        combined_units.append(u_copy)
                        file_unit_count += 1
                file_summaries.append(
                    {"file": str(fpath), "scope": target_slug, "units": file_unit_count}
                )
            assert combined_scope is not None
            all_bundles.append({"scope": combined_scope, "units": combined_units})

        import_res = self.unit_import(
            payload=all_bundles,
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            project_root=project_root,
        )
        return {
            "files_processed": len(resolved_files),
            "files": file_summaries,
            **import_res,
        }

    def unit_get(self, unit_id: str) -> dict[str, Any]:
        self.policy.require_tool("unit.get")
        with self._conn() as conn:
            return to_plain(
                get_unit(conn, unit_id, include_target=self.policy.can_read_target())
            )

    def unit_window(
        self,
        unit_id: str,
        *,
        before: int = 5,
        after: int = 3,
        same_scope_only: bool = False,
        compact: bool = False,
        fields: list[str] | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("unit.window")
        with self._conn() as conn:
            win = to_plain(
                get_unit_window(
                    conn,
                    unit_id,
                    before=before,
                    after=after,
                    same_scope_only=same_scope_only,
                    include_target=self.policy.can_read_target(),
                )
            )
        if compact or fields:
            def _shape(u: dict[str, Any]) -> dict[str, Any]:
                shaped = _compact_unit(u) if compact else u
                return _project_unit_fields(shaped, fields)

            win["before"] = [_shape(u) for u in win["before"]]
            win["center"] = _shape(win["center"])
            win["after"] = [_shape(u) for u in win["after"]]
        return win

    def unit_next(
        self,
        *,
        scope: str | None = None,
        flag: str | None = None,
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        self.policy.require_tool("unit.next")
        with self._conn() as conn:
            unit = next_unit(
                conn,
                scope=scope,
                flag=flag,
                without_flag=without_flag,
                status=status,
                attr_filters=attr_filters,
                include_target=self.policy.can_read_target(),
            )
            return to_plain(unit) if unit is not None else None

    def unit_list(
        self,
        *,
        scope: str | None = None,
        flag: str | None = None,
        flags_any: list[str] | None = None,
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
        seq_min: int | None = None,
        seq_max: int | None = None,
        order_by: str = "seq",
        limit: int = 100,
        offset: int = 0,
        compact: bool = False,
        paginated: bool = False,
        fields: list[str] | None = None,
        max_chars: int | None = None,
        max_text_chars: int | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        self.policy.require_tool("unit.list")
        with self._conn() as conn:
            raw_units = list_units(
                conn,
                scope=scope,
                flag=flag,
                flags_any=flags_any,
                without_flag=without_flag,
                status=status,
                attr_filters=attr_filters,
                seq_min=seq_min,
                seq_max=seq_max,
                order_by=order_by,
                limit=limit,
                offset=offset,
                include_target=self.policy.can_read_target(),
            )
            return _shape_and_paginate_units(
                raw_units,
                compact=compact,
                fields=fields,
                max_text_chars=max_text_chars,
                max_chars=max_chars,
                paginated=paginated,
                limit=limit,
                offset=offset,
                total_fn=lambda: count_units(
                    conn,
                    scope=scope,
                    flag=flag,
                    flags_any=flags_any,
                    without_flag=without_flag,
                    status=status,
                    attr_filters=attr_filters,
                    seq_min=seq_min,
                    seq_max=seq_max,
                ),
            )

    def unit_put(
        self,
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
        reason: str = "",
        compact: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("unit.put")
        self._require_ctx(project_root)
        self._check_flag_permissions(set_flags=set_flags, clear_flags=clear_flags)
        if status in ("reviewed", "locked") and not self.policy.can_write_final():
            raise PermissionDeniedError(
                f"Role {self.policy.role!r} cannot set unit status to {status!r}"
            )
        if attributes is not _UNSET:
            self.policy.require_permission("units:attr")

        with self._conn(project_root=project_root) as conn:
            unit = put_unit(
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
                reason=reason,
                agent_id=self.agent_id,
                role=self.policy.role,
                force_locked=self.policy.can_write_final(),
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, scope_ids=[unit.scope_id])
            plain = to_plain(unit)
            return _compact_unit(plain, ack_only=True) if compact else plain

    def unit_put_batch(
        self,
        updates: list[dict[str, Any]],
        *,
        compact: bool = True,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("unit.put_batch")
        self._require_ctx(project_root)
        for idx, item in enumerate(updates):
            validate_batch_item_keys(
                item,
                idx,
                allowed_keys=UNIT_BATCH_ALLOWED_KEYS,
                required_keys=("unit_id",),
                key_hints=UNIT_BATCH_KEY_HINTS,
                label="Batch update item",
            )
            self._check_flag_permissions(
                set_flags=item.get("set_flags"),
                clear_flags=item.get("clear_flags"),
            )
            if item.get("status") in ("reviewed", "locked") and not self.policy.can_write_final():
                raise PermissionDeniedError(
                    f"Role {self.policy.role!r} cannot set unit status to {item.get('status')!r}"
                )
            if item.get("attributes") is not None:
                self.policy.require_permission("units:attr")

        with self._conn(project_root=project_root) as conn:
            updated_units = put_units_batch(
                conn,
                updates,
                agent_id=self.agent_id,
                role=self.policy.role,
                force_locked=self.policy.can_write_final(),
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(
                conn, scope_ids={u.scope_id for u in updated_units}
            )
            plain_list = to_plain(updated_units)
            if compact:
                plain_list = [_compact_unit(u, ack_only=True) for u in plain_list]
            return {"updated": len(plain_list), "units": plain_list}

    def unit_flag(
        self,
        unit_ids: str | list[str],
        *,
        set_flags: Any = None,
        clear_flags: list[str] | None = None,
        reason: str = "",
        project_root: str | None = None,
    ) -> list[dict[str, Any]]:
        self.policy.require_tool("unit.flag")
        self._check_flag_permissions(set_flags=set_flags, clear_flags=clear_flags)
        with self._conn(project_root=project_root) as conn:
            units = set_unit_flags(
                conn,
                unit_ids,
                set_flags=set_flags,
                clear_flags=clear_flags,
                reason=reason,
                agent_id=self.agent_id,
                role=self.policy.role,
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, scope_ids={u.scope_id for u in units})
            return to_plain(units)

    def unit_attr(
        self,
        unit_id: str,
        attributes: dict[str, Any],
        *,
        merge: bool = True,
        reason: str = "",
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("unit.attr")
        with self._conn(project_root=project_root) as conn:
            unit = set_unit_attrs(
                conn,
                unit_id,
                attributes,
                merge=merge,
                reason=reason,
                agent_id=self.agent_id,
                role=self.policy.role,
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, scope_ids=[unit.scope_id])
            return to_plain(unit)

    def unit_history(self, unit_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        self.policy.require_tool("unit.history")
        with self._conn() as conn:
            return self._redact_revisions(get_unit_history(conn, unit_id, limit=limit))

    def unit_recent_revisions(
        self,
        *,
        scope: str | None = None,
        unit_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        self.policy.require_tool("unit.recent_revisions")
        with self._conn() as conn:
            return self._redact_revisions(
                get_recent_revisions(conn, scope=scope, unit_id=unit_id, limit=limit)
            )

    def session_resume(
        self,
        *,
        scope: str | None = None,
        window_before: int = 3,
        window_after: int = 5,
        recent_limit: int = 5,
        flagged_limit: int = 10,
        attention_flags: list[str] | None = None,
        include_terms_in_window: bool = True,
        include_recent: bool = True,
        include_flagged: bool = True,
        include_next_window: bool = True,
        compact: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        """Return a single-call bootstrap payload for resuming a translation or review session."""
        self.policy.require_tool("session.resume")
        include_target = self.policy.can_read_target()

        with self._conn(project_root=project_root) as conn:
            counts = self._collect_counts(conn, scope=scope)

            summaries_grouped: dict[str, list[dict[str, Any]]] = {
                "handoff": [],
                "style": [],
                "recap": [],
                "lookahead": [],
            }
            if self.policy.has_permission("summaries:read"):
                for kind_name, cap in (
                    ("handoff", 3),
                    ("style", 5),
                    ("recap", 5),
                    ("lookahead", 5),
                ):
                    raw_sums = to_plain(
                        list_summaries(
                            conn,
                            scope=scope,
                            kind=kind_name,
                            include_global=True,
                            limit=cap,
                        )
                    )
                    summaries_grouped[kind_name] = (
                        [_compact_summary(s) for s in raw_sums] if compact else raw_sums
                    )

            recent_units: list[dict[str, Any]] = []
            recent_revs: list[dict[str, Any]] = []
            if include_recent:
                raw_recent = to_plain(
                    list_units(
                        conn,
                        scope=scope,
                        order_by="updated_at_desc",
                        limit=recent_limit,
                        include_target=include_target,
                    )
                )
                recent_units = (
                    [_compact_unit(u) for u in raw_recent] if compact else raw_recent
                )
                recent_revs = self._redact_revisions(
                    get_recent_revisions(conn, scope=scope, limit=recent_limit)
                )

            flagged_units: list[dict[str, Any]] = []
            if include_flagged:
                if attention_flags is not None:
                    raw_flagged = to_plain(
                        list_units(
                            conn,
                            scope=scope,
                            flags_any=attention_flags,
                            limit=flagged_limit,
                            include_target=include_target,
                        )
                    )
                else:
                    raw_flagged = to_plain(
                        list_units(
                            conn,
                            scope=scope,
                            exclude_flags_for_any=TERMINAL_PROGRESS_FLAGS,
                            limit=flagged_limit,
                            include_target=include_target,
                        )
                    )
                flagged_units = (
                    [_compact_unit(u, include_text=False) for u in raw_flagged]
                    if compact
                    else raw_flagged
                )

            nxt_plain: dict[str, Any] | None = None
            next_win: dict[str, Any] | None = None
            window_terms: dict[str, Any] | None = None
            if include_next_window:
                preset = get_workflow_preset(self.ctx.config.workflow)
                nxt = next_unit(
                    conn,
                    scope=scope,
                    without_flag=preset["done_flag"],
                    include_target=include_target,
                )
                if nxt is not None:
                    nxt_raw = to_plain(nxt)
                    nxt_plain = _compact_unit(nxt_raw) if compact else nxt_raw
                    win_raw = to_plain(
                        get_unit_window(
                            conn,
                            nxt.id,
                            before=window_before,
                            after=window_after,
                            include_target=include_target,
                        )
                    )
                    if compact:
                        next_win = {
                            "before": [_compact_unit(u) for u in win_raw["before"]],
                            "center": _compact_unit(win_raw["center"]),
                            "after": [_compact_unit(u) for u in win_raw["after"]],
                        }
                    else:
                        next_win = win_raw
                    if include_terms_in_window and self.policy.has_permission("glossary:read"):
                        terms_raw = to_plain(
                            scan_terms(
                                conn,
                                unit_id=nxt.id,
                                before=window_before,
                                after=window_after,
                                scope=scope,
                                include_entities=self.policy.has_permission("entities:read"),
                            )
                        )
                        if compact:
                            window_terms = {
                                "terms": [
                                    {
                                        "term": _compact_term(h["term"]),
                                        "matched_forms": h["matched_forms"],
                                        "count": h["count"],
                                    }
                                    for h in terms_raw["terms"]
                                ],
                                "entities": terms_raw["entities"],
                            }
                        else:
                            window_terms = terms_raw

        return {
            "project": {
                "name": self.ctx.config.project_name,
                "source_lang": self.ctx.config.source_lang,
                "target_lang": self.ctx.config.target_lang,
                "workflow": self.ctx.config.workflow,
                "export_mode": self.ctx.config.export.mode,
            },
            "role": self.policy.role,
            "scope": scope,
            "counts": counts,
            "summaries": summaries_grouped,
            "recent_units": recent_units,
            "recent_revisions": recent_revs,
            "flagged_units": flagged_units,
            "next_unit": nxt_plain,
            "next_window": next_win,
            "window_terms": window_terms,
        }

    def unit_revert(
        self, unit_id: str, revision_id: int, *, mode: str = "undo", project_root: str | None = None
    ) -> dict[str, Any]:
        self.policy.require_tool("unit.revert")
        with self._conn(project_root=project_root) as conn:
            unit = revert_unit(
                conn,
                unit_id,
                revision_id,
                mode=mode,
                agent_id=self.agent_id,
                role=self.policy.role,
                force_locked=self.policy.can_write_final(),
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, scope_ids=[unit.scope_id])
            return to_plain(unit)

    def summary_put(
        self,
        *,
        content: str,
        kind: str = "recap",
        title: str = "",
        summary_id: str | None = None,
        scope: str | None = None,
        start_unit_id: str | None = None,
        end_unit_id: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("summary.put")
        with self._conn(project_root=project_root) as conn:
            summary = put_summary(
                conn,
                content=content,
                kind=kind,
                title=title,
                summary_id=summary_id,
                scope=scope,
                start_unit_id=start_unit_id,
                end_unit_id=end_unit_id,
                agent_id=self.agent_id,
                role=self.policy.role,
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, memory=True)
            return to_plain(summary)

    def summary_get(self, summary_id: str) -> dict[str, Any]:
        self.policy.require_tool("summary.get")
        with self._conn() as conn:
            return to_plain(get_summary(conn, summary_id))

    def summary_list(
        self, *, scope: str | None = None, kind: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        self.policy.require_tool("summary.list")
        with self._conn() as conn:
            return to_plain(list_summaries(conn, scope=scope, kind=kind, limit=limit))

    def summary_delete(
        self, summary_id: str, *, project_root: str | None = None
    ) -> dict[str, Any]:
        self.policy.require_tool("summary.delete")
        with self._conn(project_root=project_root) as conn:
            delete_summary(conn, summary_id)
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, memory=True)
            return {"deleted": summary_id}

    def entity_put(
        self,
        *,
        canonical_name: str,
        target_name: str = "",
        kind: str = "character",
        aliases: list[str] | None = None,
        voice_notes: str = "",
        traits: dict[str, Any] | None = None,
        first_seen_unit_id: str | None = None,
        entity_id: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("entity.put")
        with self._conn(project_root=project_root) as conn:
            ent = put_entity(
                conn,
                canonical_name=canonical_name,
                target_name=target_name,
                kind=kind,
                aliases=aliases,
                voice_notes=voice_notes,
                traits=traits,
                first_seen_unit_id=first_seen_unit_id,
                entity_id=entity_id,
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, memory=True)
            return to_plain(ent)

    def entity_get(self, entity_id_or_name: str) -> dict[str, Any]:
        self.policy.require_tool("entity.get")
        with self._conn() as conn:
            return to_plain(get_entity(conn, entity_id_or_name))

    def entity_list(self, *, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        self.policy.require_tool("entity.list")
        with self._conn() as conn:
            return to_plain(list_entities(conn, kind=kind, limit=limit))

    def entity_state_add(
        self,
        entity_id_or_name: str,
        *,
        state_notes: str,
        traits: dict[str, Any] | None = None,
        scope: str | None = None,
        start_unit_id: str | None = None,
        end_unit_id: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("entity.state_add")
        with self._conn(project_root=project_root) as conn:
            st = add_entity_state(
                conn,
                entity_id_or_name,
                state_notes=state_notes,
                traits=traits,
                scope=scope,
                start_unit_id=start_unit_id,
                end_unit_id=end_unit_id,
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, memory=True)
            return to_plain(st)

    def entity_state_list(self, entity_id_or_name: str) -> list[dict[str, Any]]:
        self.policy.require_tool("entity.state_list")
        with self._conn() as conn:
            return to_plain(list_entity_states(conn, entity_id_or_name))

    def term_put(
        self,
        *,
        source_term: str,
        target_term: str = "",
        aliases: list[str] | None = None,
        category: str = "general",
        usage_notes: str = "",
        case_sensitive: bool = False,
        locked: bool = False,
        scope: str | None = None,
        term_id: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("term.put")
        self._require_ctx(project_root)
        if locked and not self.policy.can_lock_glossary():
            raise PermissionDeniedError(
                f"Role {self.policy.role!r} lacks 'glossary:lock' permission"
            )
        with self._conn(project_root=project_root) as conn:
            term = put_term(
                conn,
                source_term=source_term,
                target_term=target_term,
                aliases=aliases,
                category=category,
                usage_notes=usage_notes,
                case_sensitive=case_sensitive,
                locked=locked,
                scope=scope,
                term_id=term_id,
                force_locked=self.policy.can_lock_glossary(),
            )
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, glossary=True)
            return to_plain(term)

    def term_put_batch(
        self,
        terms: list[dict[str, Any]],
        *,
        compact: bool = True,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("term.put_batch")
        self._require_ctx(project_root)
        for idx, item in enumerate(terms):
            validate_batch_item_keys(
                item,
                idx,
                allowed_keys=TERM_BATCH_ALLOWED_KEYS,
                required_keys=("source_term",),
                key_hints=TERM_BATCH_KEY_HINTS,
                label="Batch term item",
            )
            if item.get("locked") and not self.policy.can_lock_glossary():
                raise PermissionDeniedError(
                    f"Role {self.policy.role!r} lacks 'glossary:lock' permission"
                )
        with self._conn(project_root=project_root) as conn:
            saved_terms = put_terms_batch(
                conn,
                terms,
                force_locked=self.policy.can_lock_glossary(),
            )
            if saved_terms:
                assert self.projector is not None
                self.projector.maybe_auto_export(conn, glossary=True)
            plain_list = to_plain(saved_terms)
            if compact:
                plain_list = [_compact_term(t) for t in plain_list]
            return {"updated": len(plain_list), "terms": plain_list}

    def term_get(self, term_id_or_source: str, *, scope: str | None = None) -> dict[str, Any]:
        self.policy.require_tool("term.get")
        with self._conn() as conn:
            return to_plain(get_term(conn, term_id_or_source, scope=scope))

    def term_list(
        self,
        *,
        category: str | None = None,
        scope: str | None = None,
        locked: bool | None = None,
        limit: int = 500,
        compact: bool = False,
        paginated: bool = False,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        self.policy.require_tool("term.list")
        with self._conn() as conn:
            terms_out = to_plain(
                list_terms(conn, category=category, scope=scope, locked=locked, limit=limit)
            )
        if compact:
            terms_out = [_compact_term(t) for t in terms_out]
        if not paginated:
            return terms_out
        return {
            "items": terms_out,
            "returned": len(terms_out),
            "limit": int(limit),
            "has_more": len(terms_out) == int(limit),
        }

    def term_lock(
        self,
        term_id_or_source: str,
        *,
        locked: bool = True,
        scope: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("term.lock")
        with self._conn(project_root=project_root) as conn:
            term = lock_term(conn, term_id_or_source, locked=locked, scope=scope)
            assert self.projector is not None
            self.projector.maybe_auto_export(conn, glossary=True)
            return to_plain(term)

    def term_scan(
        self,
        *,
        text: str | None = None,
        unit_id: str | None = None,
        before: int = 0,
        after: int = 0,
        scope: str | None = None,
        include_entities: bool = True,
        compact: bool = False,
    ) -> dict[str, Any]:
        self.policy.require_tool("term.scan")
        if unit_id is not None:
            self.policy.require_permission("units:read_source")
        with self._conn() as conn:
            res = to_plain(
                scan_terms(
                    conn,
                    text=text,
                    unit_id=unit_id,
                    before=before,
                    after=after,
                    scope=scope,
                    include_entities=include_entities and self.policy.has_permission("entities:read"),
                )
            )
        if not compact:
            return res
        return {
            "text_length": res["text_length"],
            "terms": [_compact_scan_term(h) for h in res["terms"]],
            "entities": [_compact_scan_entity(h) for h in res["entities"]],
        }

    def search_units(
        self,
        query: str,
        *,
        fields: tuple[str, ...] | list[str] = ("source", "target", "notes", "analysis"),
        return_fields: list[str] | None = None,
        scope: str | None = None,
        flag: str | None = None,
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
        limit: int = 25,
        offset: int = 0,
        compact: bool = False,
        paginated: bool = False,
        max_chars: int | None = None,
        max_text_chars: int | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        self.policy.require_tool("search.units")
        can_target = self.policy.can_read_target()
        with self._conn() as conn:
            raw_hits = search_units(
                conn,
                query,
                fields=fields,
                scope=scope,
                flag=flag,
                without_flag=without_flag,
                status=status,
                attr_filters=attr_filters,
                include_target=can_target,
                limit=limit,
                offset=offset,
            )
            return _shape_and_paginate_units(
                raw_hits,
                compact=compact,
                fields=return_fields,
                max_text_chars=max_text_chars,
                max_chars=max_chars,
                paginated=paginated,
                limit=limit,
                offset=offset,
                total_fn=lambda: count_search_units(
                    conn,
                    query,
                    fields=fields,
                    scope=scope,
                    flag=flag,
                    without_flag=without_flag,
                    status=status,
                    attr_filters=attr_filters,
                    include_target=can_target,
                ),
            )

    def search_glossary(
        self,
        query: str,
        *,
        scope: str | None = None,
        category: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        self.policy.require_tool("search.glossary")
        with self._conn() as conn:
            return to_plain(search_glossary(conn, query, scope=scope, category=category, limit=limit))

    def search_summaries(
        self,
        query: str,
        *,
        scope: str | None = None,
        kind: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        self.policy.require_tool("search.summaries")
        with self._conn() as conn:
            return to_plain(search_summaries(conn, query, scope=scope, kind=kind, limit=limit))

    def search_index(
        self,
        provider: Any,
        *,
        entity_type: str = "unit",
        field: str = "source_text",
        scope: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("search.index")
        if entity_type == "unit" and field in ("target_text", "notes") and not self.policy.can_read_target():
            raise PermissionDeniedError(
                f"Role {self.policy.role!r} cannot index target_text or notes"
            )
        if entity_type == "glossary":
            self.policy.require_permission("glossary:read")
        if entity_type == "summary":
            self.policy.require_permission("summaries:read")
        with self._conn() as conn:
            count = index_embeddings(conn, provider, entity_type=entity_type, field=field, scope=scope)
        return {"indexed": count, "entity_type": entity_type, "field": field, "model": provider.model_name}

    def search_semantic(
        self,
        query: str,
        *,
        provider: Any,
        entity_type: str = "unit",
        field: str = "source_text",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        self.policy.require_tool("search.semantic")
        if entity_type == "glossary":
            self.policy.require_permission("glossary:read")
        if entity_type == "summary":
            self.policy.require_permission("summaries:read")
        with self._conn() as conn:
            return to_plain(
                search_semantic(
                    conn,
                    query,
                    provider=provider,
                    entity_type=entity_type,
                    field=field,
                    limit=limit,
                    include_target=self.policy.can_read_target(),
                )
            )

    def export_run(
        self,
        *,
        scope: str | None = None,
        glossary: bool = False,
        memory: bool = False,
        all_items: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        self.policy.require_tool("export.run")
        written: list[Path] = []
        with self._conn(project_root=project_root) as conn:
            assert self.projector is not None
            if all_items or (not scope and not glossary and not memory):
                written = self.projector.export_all(conn)
            else:
                if scope:
                    s = get_scope(conn, scope)
                    written.extend(self.projector.export_scope(conn, s.id))
                    written.extend(self.projector.export_combined_target(conn))
                if glossary:
                    written.extend(self.projector.export_glossary(conn))
                if memory:
                    written.extend(self.projector.export_memory(conn))
                    written.extend(self.projector.export_combined_target(conn))
        return {"files": [str(p) for p in written], "count": len(written)}
