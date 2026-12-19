"""Incremental SQLite -> Markdown and JSON materializer."""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import Connection

from sarcinator.config import ProjectContext
from sarcinator.config.defaults import get_workflow_preset
from sarcinator.export.json_exp import (
    serialize_glossary,
    serialize_memory,
    serialize_project_meta,
    serialize_scope_bundle,
    to_json_text,
)
from sarcinator.export.markdown import (
    render_combined_target_md,
    render_glossary_md,
    render_memory_md,
    render_scope_bilingual_md,
    render_scope_target_md,
    render_summary_companion_md,
)
from sarcinator.models import Scope, Summary
from sarcinator.services.glossary import list_terms
from sarcinator.services.importer import get_scope, list_attrs, list_flags, list_scopes
from sarcinator.services.memory import list_entities, list_entity_states, list_summaries
from sarcinator.services.units import list_units


def _safe_filename(slug: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", slug).strip("._")
    return cleaned or "scope"


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class ExportProjector:
    """Materializes SQLite translation state into Markdown and JSON artifacts."""

    def __init__(self, ctx: ProjectContext) -> None:
        self.ctx = ctx
        self.output_dir = (ctx.root / ctx.config.export.output_dir).resolve()
        self.formats = set(ctx.config.export.formats)

    def _sync_config(self) -> None:
        prev = self.ctx.config
        cur = self.ctx.refresh_config()
        if cur is not prev:
            self.output_dir = (self.ctx.root / cur.export.output_dir).resolve()
            self.formats = set(cur.export.formats)

    def _scopes_by_id(self, conn: Connection) -> dict[str, Scope]:
        return {s.id: s for s in list_scopes(conn)}

    def _plan_companion_summaries(
        self,
        summaries: list[Summary],
        scopes_by_id: dict[str, Scope],
    ) -> list[tuple[Summary, str]]:
        target_kinds = [
            k.strip() for k in self.ctx.config.export.target_summary_kinds if k.strip()
        ]
        if not target_kinds:
            return []
        kind_order = {k: i for i, k in enumerate(target_kinds)}
        selected = [s for s in summaries if s.kind in kind_order]
        selected.sort(key=lambda s: kind_order[s.kind])
        kind_counts: dict[str, int] = {}
        for s in selected:
            kind_counts[s.kind] = kind_counts.get(s.kind, 0) + 1
        scope_stems = {_safe_filename(sc.slug) for sc in scopes_by_id.values()}
        used_names = set(scope_stems)
        planned: list[tuple[Summary, str]] = []
        for s in selected:
            if not s.id.startswith("sum_"):
                base = _safe_filename(s.id)
            elif kind_counts.get(s.kind, 0) == 1:
                base = _safe_filename(s.kind)
            else:
                base = _safe_filename(s.title.lower()) if s.title.strip() else _safe_filename(s.id)
            stem = base
            if stem in used_names:
                suffix = 2
                candidate = f"{base}-companion" if base in scope_stems else f"{base}-{suffix}"
                while candidate in used_names:
                    suffix += 1
                    candidate = f"{base}-{suffix}"
                stem = candidate
            used_names.add(stem)
            planned.append((s, stem))
        return planned

    def _select_inline_summaries(
        self,
        summaries: list[Summary],
        scope_id: str,
    ) -> list[Summary]:
        inline_kinds = [
            k.strip() for k in self.ctx.config.export.inline_target_summary_kinds if k.strip()
        ]
        if not inline_kinds:
            return []
        kind_order = {k: i for i, k in enumerate(inline_kinds)}
        matching = [
            s
            for s in summaries
            if s.kind in kind_order and (s.scope_id is None or s.scope_id == scope_id)
        ]
        matching.sort(key=lambda s: kind_order[s.kind])
        return matching

    def _select_section_headings(
        self, summaries: list[Summary], scope_id: str
    ) -> dict[str, list[tuple[int, str]]]:
        kinds = [
            k.strip().lower()
            for k in self.ctx.config.export.target_section_heading_kinds
            if k.strip()
        ]
        if not kinds:
            return {}
        single_kind = len(kinds) == 1
        out: dict[str, list[tuple[int, str]]] = {}
        for idx, kind in enumerate(kinds):
            level = 2 if single_kind else min(2 + idx, 4)
            for s in summaries:
                if s.kind.strip().lower() != kind:
                    continue
                if s.scope_id is not None and s.scope_id != scope_id:
                    continue
                if not s.start_unit_id:
                    continue
                title = s.title.strip()
                if not title:
                    continue
                out.setdefault(s.start_unit_id, []).append((level, title))
        return out

    def export_scope(self, conn: Connection, scope_ref: str) -> list[Path]:
        """Export a single scope's target MD, parallel/bilingual MD, and JSON files."""
        self._sync_config()
        preset = get_workflow_preset(self.ctx.config.workflow)
        parallel_dir = self.ctx.config.export.parallel_dir.strip() or preset["parallel_dir"]
        scope = get_scope(conn, scope_ref)
        units = list_units(conn, scope=scope.id, limit=1_000_000)
        fname = _safe_filename(scope.slug)
        written: list[Path] = []

        if "md_target" in self.formats:
            inline_sums: list[Summary] = []
            companion_links: list[tuple[str, str]] = []
            section_headings: dict[str, list[tuple[int, str]]] = {}
            need_summaries = bool(
                self.ctx.config.export.inline_target_summary_kinds
                or self.ctx.config.export.target_section_heading_kinds
                or (
                    self.ctx.config.export.target_summary_links
                    and self.ctx.config.export.target_summary_kinds
                )
            )
            if need_summaries:
                all_summaries = list_summaries(conn, limit=1_000_000)
                inline_sums = self._select_inline_summaries(all_summaries, scope.id)
                section_headings = self._select_section_headings(all_summaries, scope.id)
                if self.ctx.config.export.target_summary_links:
                    inlined_ids = {s.id for s in inline_sums}
                    planned = self._plan_companion_summaries(
                        all_summaries, self._scopes_by_id(conn)
                    )
                    for s, stem in planned:
                        if s.id in inlined_ids:
                            continue
                        if s.scope_id is None or s.scope_id == scope.id:
                            label = s.title.strip() or s.kind.replace("_", " ").title()
                            companion_links.append((label, f"{stem}.md"))
            written.append(
                _write_text(
                    self.output_dir / "target" / f"{fname}.md",
                    render_scope_target_md(
                        scope,
                        units,
                        include_notes=self.ctx.config.export.include_notes_in_target,
                        include_flag_notes=self.ctx.config.export.include_flag_notes_in_target,
                        include_analysis=self.ctx.config.export.include_analysis_in_target,
                        analysis_fields=self.ctx.config.analysis_fields,
                        placeholder_label=preset["placeholder_label"],
                        unit_label_attr=self.ctx.config.export.target_unit_label_attr,
                        companion_links=companion_links or None,
                        inline_summaries=inline_sums or None,
                        section_headings=section_headings or None,
                        section_breaks=self.ctx.config.export.target_section_breaks,
                        heading_attr=self.ctx.config.export.target_heading_attr,
                        break_flag=self.ctx.config.export.target_break_flag,
                        toc=self.ctx.config.export.target_toc,
                        toc_collapsible=self.ctx.config.export.target_toc_collapsible,
                        toc_title=self.ctx.config.export.target_toc_title,
                    ),
                )
            )
        if "md_bilingual" in self.formats or "md_parallel" in self.formats:
            written.append(
                _write_text(
                    self.output_dir / parallel_dir / f"{fname}.md",
                    render_scope_bilingual_md(
                        scope,
                        units,
                        include_flag_notes=self.ctx.config.export.include_flag_notes_in_bilingual,
                        target_label=preset["target_label"],
                        analysis_fields=self.ctx.config.analysis_fields,
                    ),
                )
            )
        if "json" in self.formats:
            written.append(
                _write_text(
                    self.output_dir / "json" / "scopes" / f"{fname}.json",
                    to_json_text(serialize_scope_bundle(scope, units)),
                )
            )
        return written

    def export_glossary(self, conn: Connection) -> list[Path]:
        """Export glossary.md and json/glossary.json."""
        self._sync_config()
        terms = list_terms(conn, limit=1_000_000)
        scopes_by_id = self._scopes_by_id(conn)
        written: list[Path] = []
        if "md_target" in self.formats or "md_bilingual" in self.formats or "md_parallel" in self.formats:
            written.append(
                _write_text(
                    self.output_dir / "glossary.md",
                    render_glossary_md(terms, scopes_by_id),
                )
            )
        if "json" in self.formats:
            written.append(
                _write_text(
                    self.output_dir / "json" / "glossary.json",
                    to_json_text(serialize_glossary(terms)),
                )
            )
        return written

    def export_memory(self, conn: Connection) -> list[Path]:
        """Export summaries.md and json/summaries.json (summaries + entities)."""
        self._sync_config()
        summaries = list_summaries(conn, limit=1_000_000)
        entities = list_entities(conn, limit=1_000_000)
        states_by_entity = {e.id: list_entity_states(conn, e.id) for e in entities}
        scopes_by_id = self._scopes_by_id(conn)
        written: list[Path] = []
        if "md_target" in self.formats or "md_bilingual" in self.formats or "md_parallel" in self.formats:
            written.append(
                _write_text(
                    self.output_dir / "summaries.md",
                    render_memory_md(summaries, entities, states_by_entity, scopes_by_id),
                )
            )
        if "json" in self.formats:
            written.append(
                _write_text(
                    self.output_dir / "json" / "summaries.json",
                    to_json_text(serialize_memory(summaries, entities, states_by_entity)),
                )
            )
        if "md_target" in self.formats:
            for s, stem in self._plan_companion_summaries(summaries, scopes_by_id):
                written.append(
                    _write_text(
                        self.output_dir / "target" / f"{stem}.md",
                        render_summary_companion_md(s),
                    )
                )
        return written

    def export_project_meta(self, conn: Connection) -> list[Path]:
        """Export json/project.json metadata snapshot."""
        self._sync_config()
        if "json" not in self.formats:
            return []
        flags = list_flags(conn)
        attrs = list_attrs(conn)
        scopes = list_scopes(conn)
        return [
            _write_text(
                self.output_dir / "json" / "project.json",
                to_json_text(serialize_project_meta(self.ctx.config, flags, attrs, scopes)),
            )
        ]

    def export_combined_target(self, conn: Connection) -> list[Path]:
        """Export a single combined target Markdown file concatenating ordered scopes."""
        self._sync_config()
        raw_name = self.ctx.config.export.target_combined_file.strip()
        if not raw_name or "md_target" not in self.formats:
            return []
        safe_name = Path(raw_name).name
        if not safe_name.lower().endswith(".md"):
            safe_name = f"{safe_name}.md"
        preset = get_workflow_preset(self.ctx.config.workflow)
        scopes_ordered = list_scopes(conn)
        need_summaries = bool(
            self.ctx.config.export.inline_target_summary_kinds
            or self.ctx.config.export.target_section_heading_kinds
            or (
                self.ctx.config.export.target_summary_links
                and self.ctx.config.export.target_summary_kinds
            )
        )
        all_summaries = list_summaries(conn, limit=1_000_000) if need_summaries else []
        global_inline_sums = (
            self._select_inline_summaries(all_summaries, "__combined__")
            if all_summaries
            else []
        )
        global_inline_sums = [s for s in global_inline_sums if s.scope_id is None]

        companion_links: list[tuple[str, str]] = []
        if self.ctx.config.export.target_summary_links and all_summaries:
            inlined_ids = {s.id for s in global_inline_sums}
            planned = self._plan_companion_summaries(
                all_summaries, self._scopes_by_id(conn)
            )
            for s, stem in planned:
                if s.id in inlined_ids:
                    continue
                label = s.title.strip() or s.kind.replace("_", " ").title()
                companion_links.append((label, f"{stem}.md"))

        sections: list[dict[str, object]] = []
        for sc in scopes_ordered:
            sc_units = list_units(conn, scope=sc.id, limit=1_000_000)
            sc_inline = [
                s
                for s in (
                    self._select_inline_summaries(all_summaries, sc.id)
                    if all_summaries
                    else []
                )
                if s.scope_id == sc.id
            ]
            sc_headings = (
                self._select_section_headings(all_summaries, sc.id)
                if all_summaries
                else {}
            )
            sections.append(
                {
                    "scope": sc,
                    "units": sc_units,
                    "inline_summaries": sc_inline,
                    "section_headings": sc_headings,
                }
            )

        rendered = render_combined_target_md(
            self.ctx.config.project_name or self.ctx.root.name,
            sections,
            include_notes=self.ctx.config.export.include_notes_in_target,
            include_flag_notes=self.ctx.config.export.include_flag_notes_in_target,
            include_analysis=self.ctx.config.export.include_analysis_in_target,
            analysis_fields=self.ctx.config.analysis_fields,
            placeholder_label=preset["placeholder_label"],
            unit_label_attr=self.ctx.config.export.target_unit_label_attr,
            companion_links=companion_links or None,
            global_inline_summaries=global_inline_sums or None,
            section_breaks=self.ctx.config.export.target_section_breaks,
            heading_attr=self.ctx.config.export.target_heading_attr,
            break_flag=self.ctx.config.export.target_break_flag,
            toc=self.ctx.config.export.target_toc,
            toc_collapsible=self.ctx.config.export.target_toc_collapsible,
            toc_title=self.ctx.config.export.target_toc_title,
        )
        return [_write_text(self.output_dir / "target" / safe_name, rendered)]

    def export_all(self, conn: Connection) -> list[Path]:
        """Materialize all scopes, glossary, summaries/entities, and project metadata."""
        self._sync_config()
        written: list[Path] = []
        for scope in list_scopes(conn):
            written.extend(self.export_scope(conn, scope.id))
        written.extend(self.export_combined_target(conn))
        written.extend(self.export_glossary(conn))
        written.extend(self.export_memory(conn))
        written.extend(self.export_project_meta(conn))
        return written

    def maybe_auto_export(
        self,
        conn: Connection,
        *,
        scope_ids: list[str] | set[str] | None = None,
        glossary: bool = False,
        memory: bool = False,
        project_meta: bool = False,
    ) -> list[Path]:
        """Incrementally export touched artifacts when export.mode == 'on_write'."""
        self._sync_config()
        if self.ctx.config.export.mode != "on_write":
            return []
        written: list[Path] = []
        for sid in sorted(set(scope_ids or [])):
            written.extend(self.export_scope(conn, sid))
        if glossary:
            written.extend(self.export_glossary(conn))
        if memory:
            written.extend(self.export_memory(conn))
            if (
                self.ctx.config.export.inline_target_summary_kinds
                or self.ctx.config.export.target_section_heading_kinds
                or (
                    self.ctx.config.export.target_summary_links
                    and self.ctx.config.export.target_summary_kinds
                )
            ):
                already = set(scope_ids or [])
                for sc in list_scopes(conn):
                    if sc.id not in already:
                        written.extend(self.export_scope(conn, sc.id))
        if self.ctx.config.export.target_combined_file.strip() and (
            scope_ids or memory or project_meta
        ):
            written.extend(self.export_combined_target(conn))
        if project_meta:
            written.extend(self.export_project_meta(conn))
        return written
