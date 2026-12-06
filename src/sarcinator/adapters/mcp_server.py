"""Role-scoped MCP server exposing Sarcinator capabilities to IDEs and agents."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from sarcinator.config import ProjectContext
from sarcinator.errors import SarcinatorError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.services.units import _UNSET


def _mcp_tool_wrapper(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (SarcinatorError, ValueError) as exc:
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapped


def create_mcp_server(
    ctx: ProjectContext,
    *,
    role: str = "admin",
    agent_id: str | None = None,
) -> MCPServer:
    """Create an MCPServer instance exposing only tools permitted for `role`."""
    resolved_agent = agent_id or f"mcp:{role}"
    gw = WorkbenchGateway(ctx, role=role, agent_id=resolved_agent)

    instructions = (
        f"Sarcinator translation workbench ({ctx.config.source_lang} -> {ctx.config.target_lang}). "
        f"Active role: {gw.policy.role}. Only tools permitted for this role are exposed."
    )
    server = MCPServer(
        name=f"sarcinator-{gw.policy.role}",
        title=f"Sarcinator ({gw.policy.role})",
        instructions=instructions,
        log_level="WARNING",
    )

    def register(canonical_name: str, mcp_name: str, description: str, fn: Callable[..., Any]) -> None:
        if gw.policy.can_invoke_tool(canonical_name):
            server.add_tool(_mcp_tool_wrapper(fn), name=mcp_name, description=description)

    # Project & schema
    def project_info() -> dict[str, Any]:
        return gw.project_info()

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

    # Scopes & canonical import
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
    ) -> dict[str, Any]:
        return gw.unit_import(
            payload=bundle,
            on_conflict=on_conflict,
            overwrite_target=overwrite_target,
            auto_define_flags=auto_define_flags,
        )

    # Units, flags, attributes, revisions
    def unit_get(unit_id: str) -> dict[str, Any]:
        return gw.unit_get(unit_id)

    def unit_window(
        unit_id: str,
        before: int = 5,
        after: int = 3,
        same_scope_only: bool = False,
    ) -> dict[str, Any]:
        return gw.unit_window(
            unit_id, before=before, after=after, same_scope_only=same_scope_only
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
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
        seq_min: int | None = None,
        seq_max: int | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return gw.unit_list(
            scope=scope,
            flag=flag,
            without_flag=without_flag,
            status=status,
            attr_filters=attr_filters,
            seq_min=seq_min,
            seq_max=seq_max,
            limit=limit,
            offset=offset,
        )

    def unit_put(
        unit_id: str,
        target_text: str | None = None,
        notes: str | None = None,
        status: str | None = None,
        set_flags: list[str] | dict[str, Any] | None = None,
        clear_flags: list[str] | None = None,
        attributes: dict[str, Any] | None = None,
        merge_attributes: bool = True,
        reason: str = "",
    ) -> dict[str, Any]:
        return gw.unit_put(
            unit_id,
            target_text=_UNSET if target_text is None else target_text,
            notes=_UNSET if notes is None else notes,
            status=_UNSET if status is None else status,
            set_flags=set_flags,
            clear_flags=clear_flags,
            attributes=_UNSET if attributes is None else attributes,
            merge_attributes=merge_attributes,
            reason=reason,
        )

    def unit_flag(
        unit_ids: list[str],
        set_flags: list[str] | dict[str, Any] | None = None,
        clear_flags: list[str] | None = None,
        reason: str = "",
    ) -> list[dict[str, Any]]:
        return gw.unit_flag(
            unit_ids, set_flags=set_flags, clear_flags=clear_flags, reason=reason
        )

    def unit_attr(
        unit_id: str,
        attributes: dict[str, Any],
        merge: bool = True,
        reason: str = "",
    ) -> dict[str, Any]:
        return gw.unit_attr(unit_id, attributes, merge=merge, reason=reason)

    def unit_history(unit_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return gw.unit_history(unit_id, limit=limit)

    def unit_revert(unit_id: str, revision_id: int) -> dict[str, Any]:
        return gw.unit_revert(unit_id, revision_id)

    # Summaries & entities
    def summary_put(
        content: str,
        kind: str = "recap",
        title: str = "",
        summary_id: str | None = None,
        scope: str | None = None,
        start_unit_id: str | None = None,
        end_unit_id: str | None = None,
    ) -> dict[str, Any]:
        return gw.summary_put(
            content=content,
            kind=kind,
            title=title,
            summary_id=summary_id,
            scope=scope,
            start_unit_id=start_unit_id,
            end_unit_id=end_unit_id,
        )

    def summary_get(summary_id: str) -> dict[str, Any]:
        return gw.summary_get(summary_id)

    def summary_list(
        scope: str | None = None, kind: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        return gw.summary_list(scope=scope, kind=kind, limit=limit)

    def summary_delete(summary_id: str) -> dict[str, Any]:
        return gw.summary_delete(summary_id)

    def entity_put(
        canonical_name: str,
        target_name: str = "",
        kind: str = "character",
        aliases: list[str] | None = None,
        voice_notes: str = "",
        traits: dict[str, Any] | None = None,
        first_seen_unit_id: str | None = None,
        entity_id: str | None = None,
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
    ) -> dict[str, Any]:
        return gw.entity_state_add(
            entity_id_or_name,
            state_notes=state_notes,
            traits=traits,
            scope=scope,
            start_unit_id=start_unit_id,
            end_unit_id=end_unit_id,
        )

    def entity_state_list(entity_id_or_name: str) -> list[dict[str, Any]]:
        return gw.entity_state_list(entity_id_or_name)

    # Glossary & CJK term scanning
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
        )

    def term_get(term_id_or_source: str, scope: str | None = None) -> dict[str, Any]:
        return gw.term_get(term_id_or_source, scope=scope)

    def term_list(
        category: str | None = None,
        scope: str | None = None,
        locked: bool | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        return gw.term_list(category=category, scope=scope, locked=locked, limit=limit)

    def term_lock(
        term_id_or_source: str, locked: bool = True, scope: str | None = None
    ) -> dict[str, Any]:
        return gw.term_lock(term_id_or_source, locked=locked, scope=scope)

    def term_scan(
        text: str | None = None,
        unit_id: str | None = None,
        before: int = 0,
        after: int = 0,
        scope: str | None = None,
        include_entities: bool = True,
    ) -> dict[str, Any]:
        return gw.term_scan(
            text=text,
            unit_id=unit_id,
            before=before,
            after=after,
            scope=scope,
            include_entities=include_entities,
        )

    # Search & export
    def search_units(
        query: str,
        fields: list[str] | None = None,
        scope: str | None = None,
        flag: str | None = None,
        without_flag: str | None = None,
        status: str | None = None,
        attr_filters: dict[str, Any] | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        return gw.search_units(
            query,
            fields=fields or ("source", "target", "notes"),
            scope=scope,
            flag=flag,
            without_flag=without_flag,
            status=status,
            attr_filters=attr_filters,
            limit=limit,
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
    ) -> dict[str, Any]:
        return gw.export_run(
            scope=scope, glossary=glossary, memory=memory, all_items=all_items
        )

    registrations: list[tuple[str, str, str, Callable[..., Any]]] = [
        ("project.info", "project_info", "Inspect project config, counts, flags, and active role permissions.", project_info),
        ("flag.define", "flag_define", "Register or update a unit flag definition.", flag_define),
        ("flag.list", "flag_list", "List all defined unit flags.", flag_list),
        ("attr.define", "attr_define", "Register or update a custom attribute schema.", attr_define),
        ("attr.list", "attr_list", "List all defined custom attributes.", attr_list),
        ("scope.upsert", "scope_upsert", "Create or update a logical scope (chapter/arc/scene).", scope_upsert),
        ("scope.list", "scope_list", "List all logical scopes in order.", scope_list),
        ("unit.import", "unit_import", "Import canonical scope and unit bundles.", unit_import),
        ("unit.get", "unit_get", "Fetch a single unit by ID.", unit_get),
        ("unit.window", "unit_window", "Fetch a sliding context window around a unit.", unit_window),
        ("unit.next", "unit_next", "Find the next unit matching status, flag, or attribute filters.", unit_next),
        ("unit.list", "unit_list", "List units matching scope, flag, status, or attribute filters.", unit_list),
        ("unit.put", "unit_put", "Write or update unit translation, notes, status, flags, or attributes.", unit_put),
        ("unit.flag", "unit_flag", "Set or clear flags on one or more units.", unit_flag),
        ("unit.attr", "unit_attr", "Set or update custom attributes on a unit.", unit_attr),
        ("unit.history", "unit_history", "Inspect revision history for a unit.", unit_history),
        ("unit.revert", "unit_revert", "Revert a unit field to a previous revision.", unit_revert),
        ("summary.put", "summary_put", "Create or update a scoped recap, look-ahead note, or style guide.", summary_put),
        ("summary.get", "summary_get", "Fetch a summary by ID.", summary_get),
        ("summary.list", "summary_list", "List summaries filtered by scope or kind.", summary_list),
        ("summary.delete", "summary_delete", "Delete a summary by ID.", summary_delete),
        ("entity.put", "entity_put", "Create or update a character, location, or world entity card.", entity_put),
        ("entity.get", "entity_get", "Fetch an entity by ID or canonical name.", entity_get),
        ("entity.list", "entity_list", "List registered entities.", entity_list),
        ("entity.state_add", "entity_state_add", "Record a scope- or range-specific entity state evolution.", entity_state_add),
        ("entity.state_list", "entity_state_list", "List chronological state updates for an entity.", entity_state_list),
        ("term.put", "term_put", "Create or update a glossary term.", term_put),
        ("term.get", "term_get", "Fetch a glossary term by ID or source term.", term_get),
        ("term.list", "term_list", "List glossary terms.", term_list),
        ("term.lock", "term_lock", "Lock or unlock a canonical glossary term.", term_lock),
        ("term.scan", "term_scan", "Scan raw text or a unit window for matching glossary terms and entities (CJK-safe).", term_scan),
        ("search.units", "search_units", "Search units across source, target, and notes (CJK + Latin).", search_units),
        ("search.glossary", "search_glossary", "Search glossary terms, aliases, and notes.", search_glossary),
        ("search.summaries", "search_summaries", "Search summaries and look-ahead notes.", search_summaries),
        ("export.run", "export_run", "Materialize SQLite state into Markdown and JSON exports.", export_run),
    ]

    for canonical_name, mcp_name, desc, fn in registrations:
        register(canonical_name, mcp_name, desc, fn)

    return server


def run_mcp_server(
    ctx: ProjectContext,
    *,
    role: str = "admin",
    agent_id: str | None = None,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Start the role-scoped MCP server."""
    server = create_mcp_server(ctx, role=role, agent_id=agent_id)
    if transport == "stdio":
        server.run(transport="stdio")
    elif transport == "streamable-http":
        server.run(transport="streamable-http", host=host, port=port)
    elif transport == "sse":
        server.run(transport="sse", host=host, port=port)
    else:
        raise ValueError(f"Unsupported MCP transport: {transport!r}")
