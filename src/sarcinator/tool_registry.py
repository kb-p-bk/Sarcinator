"""Shared role-filtered tool registry consumed by both MCPServer and AgentRunner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, NotRequired, TypedDict

from mcp.server.mcpserver.tools import Tool as MCPToolDef
from pydantic import ConfigDict, Field, with_config

from sarcinator.gateway import WorkbenchGateway
from sarcinator.services.units import _UNSET


@with_config(ConfigDict(extra="forbid"))
class UnitBatchUpdateItem(TypedDict):
    """Typed payload item for `unit_put_batch`."""

    unit_id: str
    target_text: NotRequired[str | None]
    notes: NotRequired[str | None]
    analysis: NotRequired[dict[str, Any] | None]
    merge_analysis: NotRequired[bool]
    status: NotRequired[str | None]
    set_flags: NotRequired[list[str] | dict[str, Any] | None]
    clear_flags: NotRequired[list[str] | None]
    attributes: NotRequired[dict[str, Any] | None]
    merge_attributes: NotRequired[bool]
    reason: NotRequired[str | None]


@with_config(ConfigDict(extra="forbid"))
class TermBatchPutItem(TypedDict):
    """Typed payload item for `term_put_batch`."""

    source_term: str
    target_term: NotRequired[str | None]
    aliases: NotRequired[list[str] | None]
    category: NotRequired[str | None]
    usage_notes: NotRequired[str | None]
    case_sensitive: NotRequired[bool]
    locked: NotRequired[bool]
    scope: NotRequired[str | None]
    term_id: NotRequired[str | None]


@dataclass(frozen=True, slots=True)
class RegisteredTool:
    """A single role-filtered Sarcinator tool with JSON Schema and callable handler."""

    canonical_name: str
    name: str
    description: str
    fn: Callable[..., Any]
    parameters: dict[str, Any]

    def call(self, arguments: dict[str, Any] | None = None) -> Any:
        """Invoke the tool with keyword arguments."""
        return self.fn(**(arguments or {}))


def build_gateway_tools(gw: WorkbenchGateway) -> list[RegisteredTool]:
    """Build all tools permitted by `gw.policy` with JSON Schemas."""

    def project_info(project_root: str | None = None) -> dict[str, Any]:
        return gw.project_info(project_root=project_root)

    def project_open(path: str = ".") -> dict[str, Any]:
        return gw.project_open(path)

    def project_init(
        path: str,
        source_lang: str,
        target_lang: str,
        project_name: str = "",
        workflow: str = "translation",
        analysis_fields: list[str] | None = None,
        export_mode: str = "on_write",
        include_notes_in_target: bool = False,
        include_flag_notes_in_target: bool = False,
        include_flag_notes_in_bilingual: bool = False,
        include_analysis_in_target: bool | None = None,
        parallel_dir: str = "",
        target_unit_label_attr: str = "",
        target_summary_kinds: list[str] | None = None,
        inline_target_summary_kinds: list[str] | None = None,
        target_summary_links: bool = False,
        target_section_heading_kinds: list[str] | None = None,
        target_section_breaks: bool = False,
        target_heading_attr: str = "",
        target_break_flag: str = "",
        target_toc: bool = False,
        target_toc_collapsible: bool = False,
        target_toc_title: str = "Contents",
        target_combined_file: str = "",
        flags: list[str | dict[str, Any]] | None = None,
        attributes: list[str | dict[str, Any]] | None = None,
        overwrite: bool = False,
        activate: bool = True,
    ) -> dict[str, Any]:
        return gw.project_init(
            path,
            source_lang=source_lang,
            target_lang=target_lang,
            project_name=project_name,
            workflow=workflow,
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
            flags=flags,  # type: ignore[arg-type]
            attributes=attributes,  # type: ignore[arg-type]
            overwrite=overwrite,
            activate=activate,
        )

    def flag_define(
        name: str,
        description: str = "",
        value_type: str = "bool",
        allowed_values: list[str] | None = None,
        category: str = "custom",
    ) -> dict[str, Any]:
        return gw.flag_define(
            {
                "name": name,
                "description": description,
                "value_type": value_type,
                "allowed_values": allowed_values or [],
                "category": category,
            }
        )

    def flag_list() -> list[dict[str, Any]]:
        return gw.flag_list()

    def attr_define(
        name: str,
        target_kind: str = "unit",
        value_type: str = "string",
        description: str = "",
        default: Any = None,
    ) -> dict[str, Any]:
        return gw.attr_define(
            {
                "name": name,
                "target_kind": target_kind,
                "value_type": value_type,
                "description": description,
                "default": default,
            }
        )

    def attr_list() -> list[dict[str, Any]]:
        return gw.attr_list()

    def scope_upsert(
        slug: str,
        title: str = "",
        kind: str = "chapter",
        seq: int | None = None,
        parent_slug: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "slug": slug,
            "title": title,
            "kind": kind,
            "attributes": attributes or {},
        }
        if seq is not None:
            data["seq"] = seq
        if parent_slug is not None:
            data["parent_slug"] = parent_slug
        return gw.scope_upsert(data)

    def scope_list() -> list[dict[str, Any]]:
        return gw.scope_list()

    def unit_import(
        bundle: dict[str, Any] | list[dict[str, Any]],
        on_conflict: str = "error",
        overwrite_target: bool = False,
        auto_define_flags: bool = True,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.unit_import(
            payload=bundle,
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            auto_define_flags=auto_define_flags,
            project_root=project_root,
        )

    def ingest_text(
        file_path: str,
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
        on_conflict: str = "error",
        overwrite_target: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.ingest_text(
            file_path,
            scope,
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
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            project_root=project_root,
        )

    def ingest_batch(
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
        return gw.ingest_batch(
            paths=paths,
            glob_pattern=glob_pattern,
            scope_mode=scope_mode,
            scope=scope,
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
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            project_root=project_root,
        )

    def unit_get(unit_id: str) -> dict[str, Any]:
        return gw.unit_get(unit_id)

    def unit_window(
        unit_id: str,
        before: int = 5,
        after: int = 3,
        same_scope_only: bool = False,
        compact: bool = False,
        fields: list[str] | None = None,
    ) -> dict[str, Any]:
        return gw.unit_window(
            unit_id,
            before=before,
            after=after,
            same_scope_only=same_scope_only,
            compact=compact,
            fields=fields,
        )

    def unit_next(
        scope: str | None = None,
        flag: str | None = None,
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        return gw.unit_next(
            scope=scope,
            flag=flag,
            without_flag=without_flag,
            status=status,
            attr_filters=attr_filters,
        )

    def unit_list(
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
        paginated: bool = True,
        fields: list[str] | None = None,
        max_chars: int | None = 20000,
        max_text_chars: int | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        return gw.unit_list(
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
            compact=compact,
            paginated=paginated,
            fields=fields,
            max_chars=max_chars,
            max_text_chars=max_text_chars,
        )

    def unit_put(
        unit_id: str,
        target_text: str | None = None,
        notes: str | None = None,
        analysis: dict[str, Any] | None = None,
        merge_analysis: bool = True,
        status: str | None = None,
        set_flags: list[str] | dict[str, Any] | None = None,
        clear_flags: list[str] | None = None,
        attributes: dict[str, Any] | None = None,
        merge_attributes: bool = True,
        reason: str = "",
        compact: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.unit_put(
            unit_id,
            target_text=_UNSET if target_text is None else target_text,
            notes=_UNSET if notes is None else notes,
            analysis=_UNSET if analysis is None else analysis,
            merge_analysis=merge_analysis,
            status=_UNSET if status is None else status,
            set_flags=set_flags,
            clear_flags=clear_flags,
            attributes=_UNSET if attributes is None else attributes,
            merge_attributes=merge_attributes,
            reason=reason,
            compact=compact,
            project_root=project_root,
        )

    def unit_put_batch(
        updates: Annotated[list[UnitBatchUpdateItem], Field(min_length=1)],
        compact: bool = True,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.unit_put_batch(
            updates, compact=compact, project_root=project_root  # type: ignore[arg-type]
        )

    def unit_flag(
        unit_ids: list[str],
        set_flags: list[str] | dict[str, Any] | None = None,
        clear_flags: list[str] | None = None,
        reason: str = "",
        project_root: str | None = None,
    ) -> list[dict[str, Any]]:
        return gw.unit_flag(
            unit_ids,
            set_flags=set_flags,
            clear_flags=clear_flags,
            reason=reason,
            project_root=project_root,
        )

    def unit_attr(
        unit_id: str,
        attributes: dict[str, Any],
        merge: bool = True,
        reason: str = "",
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.unit_attr(
            unit_id, attributes, merge=merge, reason=reason, project_root=project_root
        )

    def unit_history(unit_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return gw.unit_history(unit_id, limit=limit)

    def unit_recent_revisions(
        scope: str | None = None,
        unit_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        return gw.unit_recent_revisions(scope=scope, unit_id=unit_id, limit=limit)

    def session_resume(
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
        return gw.session_resume(
            scope=scope,
            window_before=window_before,
            window_after=window_after,
            recent_limit=recent_limit,
            flagged_limit=flagged_limit,
            attention_flags=attention_flags,
            include_terms_in_window=include_terms_in_window,
            include_recent=include_recent,
            include_flagged=include_flagged,
            include_next_window=include_next_window,
            compact=compact,
            project_root=project_root,
        )

    def unit_revert(
        unit_id: str,
        revision_id: int,
        mode: str = "undo",
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.unit_revert(unit_id, revision_id, mode=mode, project_root=project_root)

    def summary_put(
        content: str,
        kind: str = "recap",
        title: str = "",
        summary_id: str | None = None,
        scope: str | None = None,
        start_unit_id: str | None = None,
        end_unit_id: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.summary_put(
            content=content,
            kind=kind,
            title=title,
            summary_id=summary_id,
            scope=scope,
            start_unit_id=start_unit_id,
            end_unit_id=end_unit_id,
            project_root=project_root,
        )

    def summary_get(summary_id: str) -> dict[str, Any]:
        return gw.summary_get(summary_id)

    def summary_list(
        scope: str | None = None, kind: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        return gw.summary_list(scope=scope, kind=kind, limit=limit)

    def summary_delete(
        summary_id: str, project_root: str | None = None
    ) -> dict[str, Any]:
        return gw.summary_delete(summary_id, project_root=project_root)

    def entity_put(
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
        return gw.entity_put(
            canonical_name=canonical_name,
            target_name=target_name,
            kind=kind,
            aliases=aliases,
            voice_notes=voice_notes,
            traits=traits,
            first_seen_unit_id=first_seen_unit_id,
            entity_id=entity_id,
            project_root=project_root,
        )

    def entity_get(entity_id_or_name: str) -> dict[str, Any]:
        return gw.entity_get(entity_id_or_name)

    def entity_list(kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        return gw.entity_list(kind=kind, limit=limit)

    def entity_state_add(
        entity_id_or_name: str,
        state_notes: str,
        traits: dict[str, Any] | None = None,
        scope: str | None = None,
        start_unit_id: str | None = None,
        end_unit_id: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.entity_state_add(
            entity_id_or_name,
            state_notes=state_notes,
            traits=traits,
            scope=scope,
            start_unit_id=start_unit_id,
            end_unit_id=end_unit_id,
            project_root=project_root,
        )

    def entity_state_list(entity_id_or_name: str) -> list[dict[str, Any]]:
        return gw.entity_state_list(entity_id_or_name)

    def term_put(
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
        return gw.term_put(
            source_term=source_term,
            target_term=target_term,
            aliases=aliases,
            category=category,
            usage_notes=usage_notes,
            case_sensitive=case_sensitive,
            locked=locked,
            scope=scope,
            term_id=term_id,
            project_root=project_root,
        )

    def term_put_batch(
        terms: Annotated[list[TermBatchPutItem], Field(min_length=1)],
        compact: bool = True,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.term_put_batch(
            terms, compact=compact, project_root=project_root  # type: ignore[arg-type]
        )

    def term_get(term_id_or_source: str, scope: str | None = None) -> dict[str, Any]:
        return gw.term_get(term_id_or_source, scope=scope)

    def term_list(
        category: str | None = None,
        scope: str | None = None,
        locked: bool | None = None,
        limit: int = 500,
        compact: bool = False,
        paginated: bool = True,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        return gw.term_list(
            category=category,
            scope=scope,
            locked=locked,
            limit=limit,
            compact=compact,
            paginated=paginated,
        )

    def term_lock(
        term_id_or_source: str,
        locked: bool = True,
        scope: str | None = None,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.term_lock(
            term_id_or_source, locked=locked, scope=scope, project_root=project_root
        )

    def term_scan(
        text: str | None = None,
        unit_id: str | None = None,
        before: int = 0,
        after: int = 0,
        scope: str | None = None,
        include_entities: bool = True,
        compact: bool = False,
    ) -> dict[str, Any]:
        return gw.term_scan(
            text=text,
            unit_id=unit_id,
            before=before,
            after=after,
            scope=scope,
            include_entities=include_entities,
            compact=compact,
        )

    def search_units(
        query: str,
        fields: list[str] | None = None,
        return_fields: list[str] | None = None,
        scope: str | None = None,
        flag: str | None = None,
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
        limit: int = 25,
        offset: int = 0,
        compact: bool = False,
        paginated: bool = True,
        max_chars: int | None = 20000,
        max_text_chars: int | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        return gw.search_units(
            query,
            fields=fields or ("source", "target", "notes", "analysis"),
            return_fields=return_fields,
            scope=scope,
            flag=flag,
            without_flag=without_flag,
            status=status,
            attr_filters=attr_filters,
            limit=limit,
            offset=offset,
            compact=compact,
            paginated=paginated,
            max_chars=max_chars,
            max_text_chars=max_text_chars,
        )

    def search_glossary(
        query: str,
        scope: str | None = None,
        category: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        return gw.search_glossary(query, scope=scope, category=category, limit=limit)

    def search_summaries(
        query: str,
        scope: str | None = None,
        kind: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        return gw.search_summaries(query, scope=scope, kind=kind, limit=limit)

    def export_run(
        scope: str | None = None,
        glossary: bool = False,
        memory: bool = False,
        all_items: bool = False,
        project_root: str | None = None,
    ) -> dict[str, Any]:
        return gw.export_run(
            scope=scope,
            glossary=glossary,
            memory=memory,
            all_items=all_items,
            project_root=project_root,
        )

    specs: list[tuple[str, str, str, Callable[..., Any]]] = [
        ("project.info", "project_info", "Inspect active project config, root path, counts, flags, and role permissions (pass optional project_root to guard against writing to the wrong workspace).", project_info),
        ("project.open", "project_open", "Open or switch the active Sarcinator project at runtime to the workspace containing sarcinator.toml / .sarcinator/sarcinator.db.", project_open),
        ("project.init", "project_init", "Initialize a new Sarcinator project (workflow='translation'|'editing'|'analysis', optional analysis_fields=[...]) at path and bind it as the active workspace.", project_init),
        ("flag.define", "flag_define", "Register or update a unit flag definition.", flag_define),
        ("flag.list", "flag_list", "List all defined unit flags.", flag_list),
        ("attr.define", "attr_define", "Register or update a custom attribute schema.", attr_define),
        ("attr.list", "attr_list", "List all defined custom attributes.", attr_list),
        ("scope.upsert", "scope_upsert", "Create or update a logical scope (chapter/arc/scene).", scope_upsert),
        ("scope.list", "scope_list", "List all logical scopes in order.", scope_list),
        ("unit.import", "unit_import", "Import canonical scope and unit bundles (on_conflict='error'|'skip'|'update'|'replace'; optional project_root safety guard).", unit_import),
        ("ingest.text", "ingest_text", "Parse a .txt or .md source file into units (supports mode='paragraph'|'line'|'char_budget'|'whole', paragraph_break='auto'|'double'|'single', unit_pattern, chapter_pattern, and on_conflict='replace').", ingest_text),
        ("ingest.batch", "ingest_batch", "Ingest multiple .txt/.md files via paths=[...] or glob_pattern in one transaction (scope_mode='per_file'|'single_scope', supports paragraph_break and on_conflict='replace').", ingest_batch),
        ("unit.get", "unit_get", "Fetch a single unit by ID.", unit_get),
        ("unit.window", "unit_window", "Fetch a sliding context window around a unit (supports compact=True and fields=[...] projection).", unit_window),
        ("unit.next", "unit_next", "Find the next unit matching status, flag, or attribute filters.", unit_next),
        ("unit.list", "unit_list", "List units matching scope, flag/flags_any, status, or attribute filters (supports compact=True, fields=[...] projection, max_text_chars truncation, max_chars=20000 output budget auto-capping page size with next_offset/truncated_by_budget, and paginated=True returning {items, returned, total_matching, has_more, next_offset?}).", unit_list),
        ("unit.put", "unit_put", "Write or update unit target_text, notes, structured analysis dict (merge_analysis=True), status, flags, or attributes (supports compact=True to return {id, seq, status, flags}).", unit_put),
        ("unit.put_batch", "unit_put_batch", "Apply multiple unit updates ({unit_id, target_text?, notes?, analysis?, merge_analysis?, status?, set_flags?, clear_flags?, attributes?, reason?}) in one transaction with a single export.", unit_put_batch),
        ("unit.flag", "unit_flag", "Set or clear flags on one or more units.", unit_flag),
        ("unit.attr", "unit_attr", "Set or update custom attributes on a unit.", unit_attr),
        ("unit.history", "unit_history", "Inspect revision history for a unit.", unit_history),
        ("unit.recent_revisions", "unit_recent_revisions", "List the most recent revisions across the project or a scope (for out-of-order edit tracking).", unit_recent_revisions),
        ("unit.revert", "unit_revert", "Undo a revision (mode='undo', restores old_value from before revision_id) or restore a revision snapshot (mode='restore', restores new_value).", unit_revert),
        ("session.resume", "session_resume", "One-call session bootstrap: returns counts, summaries, optional recent activity (include_recent), flagged units (include_flagged; attention_flags=null matches any non-terminal flag outside translated/reviewed/locked), next_unit window (include_next_window), and matched terms. With compact=True, flagged_units omits source_text/target_text/notes ({id, seq, status, flags, attributes}).", session_resume),
        ("summary.put", "summary_put", "Create or update a summary (kinds: 'recap', 'lookahead', 'style', 'handoff', 'plot_thread', 'introduction', 'translator_approach', or custom). Configure [export].target_summary_kinds to export companion .md files, inline_target_summary_kinds / target_summary_links to embed or link them at the top of exports/target/<scope>.md, or target_section_heading_kinds (plus target_section_breaks / target_toc / target_toc_collapsible) to inject ##/### headings, --- breaks, and a nested Table of Contents.", summary_put),
        ("summary.get", "summary_get", "Fetch a summary by ID.", summary_get),
        ("summary.list", "summary_list", "List summaries filtered by scope or kind.", summary_list),
        ("summary.delete", "summary_delete", "Delete a summary by ID.", summary_delete),
        ("entity.put", "entity_put", "Create or update a character, location, or world entity card (aliases support '*' stem wildcards like 'Brut*' and 're:<pattern>' regexes).", entity_put),
        ("entity.get", "entity_get", "Fetch an entity by ID or canonical name.", entity_get),
        ("entity.list", "entity_list", "List registered entities.", entity_list),
        ("entity.state_add", "entity_state_add", "Record a scope- or range-specific entity state evolution.", entity_state_add),
        ("entity.state_list", "entity_state_list", "List chronological state updates for an entity.", entity_state_list),
        ("term.put", "term_put", "Create or update a glossary term (aliases support '*' stem wildcards like 'consul*' / 're* public*' and 're:<pattern>' regexes).", term_put),
        ("term.put_batch", "term_put_batch", "Create or update multiple glossary terms ({source_term, target_term?, aliases?, category?, usage_notes?, case_sensitive?, locked?, scope?, term_id?}) in one transaction with a single glossary export.", term_put_batch),
        ("term.get", "term_get", "Fetch a glossary term by ID or source term.", term_get),
        ("term.list", "term_list", "List glossary terms (supports compact=True and paginated=True returning {items, returned, has_more}).", term_list),
        ("term.lock", "term_lock", "Lock or unlock a canonical glossary term.", term_lock),
        ("term.scan", "term_scan", "Scan raw text or a unit window for matching glossary terms and entities (CJK substring, spaced-script word boundaries, and '*' / 're:' inflection patterns; pass compact=True to drop term aliases/timestamps and flatten matched entries).", term_scan),
        ("search.units", "search_units", "Search units across source, target, notes, and analysis (CJK + Latin) with offset pagination (paginated=True returning {items, returned, total_matching, has_more, next_offset?}), compact=True, return_fields=[...] projection, max_text_chars snippet truncation, and max_chars=20000 output budget.", search_units),
        ("search.glossary", "search_glossary", "Search glossary terms, aliases, and notes.", search_glossary),
        ("search.summaries", "search_summaries", "Search summaries and look-ahead notes.", search_summaries),
        ("export.run", "export_run", "Materialize SQLite state into Markdown and JSON exports.", export_run),
    ]

    registered: list[RegisteredTool] = []
    for canonical_name, tool_name, desc, fn in specs:
        if not gw.policy.can_invoke_tool(canonical_name):
            continue
        meta = MCPToolDef.from_function(fn, name=tool_name, description=desc)
        registered.append(
            RegisteredTool(
                canonical_name=canonical_name,
                name=tool_name,
                description=desc,
                fn=fn,
                parameters=meta.parameters,
            )
        )
    return registered
