"""Role-scoped MCP server exposing Sarcinator capabilities to IDEs and agents."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
import inspect
import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.func_metadata import func_metadata
from mcp.types import CallToolResult, TextContent

from sarcinator.config import ProjectContext
from sarcinator.errors import SarcinatorError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.skill import read_cli_and_tools_markdown, read_skill_markdown
from sarcinator.tool_registry import build_gateway_tools


def _mcp_tool_wrapper(
    fn: Callable[..., Any],
    *,
    default_compact: bool = False,
    has_output_schema: bool = False,
    wrap_output: bool = False,
) -> Callable[..., Any]:
    @wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            result = fn(*args, **kwargs)
        except (SarcinatorError, ValueError) as exc:
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

        is_compact = bool(kwargs["compact"]) if "compact" in kwargs else default_compact
        if is_compact and result is not None:
            compact_text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            structured = (
                ({"result": result} if wrap_output else result)
                if has_output_schema
                else None
            )
            return CallToolResult(
                content=[TextContent(type="text", text=compact_text)],
                structured_content=structured,
            )
        return result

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
        f"Active role: {gw.policy.role}. Only tools permitted for this role are exposed. "
        "Workflow: start with session_resume(compact=True), read windows/terms with "
        "unit_window(..., compact=True) and term_scan(..., compact=True), write via "
        "unit_put / unit_put_batch / term_put_batch, and save checkpoints with "
        "summary_put(kind='handoff'). Read MCP resource 'sarcinator://skill' "
        "(and 'sarcinator://skill/cli-and-tools') for full usage instructions."
    )
    server = MCPServer(
        name=f"sarcinator-{gw.policy.role}",
        title=f"Sarcinator ({gw.policy.role})",
        instructions=instructions,
        log_level="WARNING",
    )

    @server.resource(
        "sarcinator://skill",
        name="sarcinator_skill",
        title="Sarcinator Skill Guide",
        description="Composable translation, review, glossary, and session workflows for Sarcinator.",
        mime_type="text/markdown",
    )
    def skill_resource() -> str:
        return read_skill_markdown()

    @server.resource(
        "sarcinator://skill/cli-and-tools",
        name="sarcinator_cli_and_tools",
        title="Sarcinator Tool & CLI Reference",
        description="Complete MCP tool catalog, built-in flags, CLI equivalents, inflection patterns, export config, and JSON import schema.",
        mime_type="text/markdown",
    )
    def skill_cli_and_tools_resource() -> str:
        return read_cli_and_tools_markdown()

    for tool in build_gateway_tools(gw):
        compact_param = inspect.signature(tool.fn).parameters.get("compact")
        default_compact = bool(compact_param is not None and compact_param.default is True)
        fn_meta = func_metadata(tool.fn)
        server.add_tool(
            _mcp_tool_wrapper(
                tool.fn,
                default_compact=default_compact,
                has_output_schema=fn_meta.output_schema is not None,
                wrap_output=fn_meta.wrap_output,
            ),
            name=tool.name,
            description=tool.description,
        )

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
