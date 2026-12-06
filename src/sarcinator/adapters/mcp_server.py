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
from sarcinator.tool_registry import build_gateway_tools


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

    for tool in build_gateway_tools(gw):
        server.add_tool(
            _mcp_tool_wrapper(tool.fn),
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
