"""Role-scoped MCP server exposing Sarcinator capabilities to IDEs and agents."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
import inspect
import json
from pathlib import Path
from typing import Any, get_type_hints
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname
import warnings

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.func_metadata import func_metadata
from mcp.types import CallToolResult, NotificationParams, TextContent

from sarcinator.config import ProjectContext, find_project_root
from sarcinator.errors import ProjectNotFoundError, SarcinatorError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.skill import read_cli_and_tools_markdown, read_skill_markdown
from sarcinator.tool_registry import build_gateway_tools


def _file_uri_to_path(uri: Any) -> Path | None:
    parsed = urlparse(str(uri))
    if parsed.scheme != "file":
        return None
    raw_path = (f"//{parsed.netloc}" if parsed.netloc else "") + unquote(parsed.path)
    if not raw_path:
        return None
    return Path(url2pathname(raw_path))


def _mcp_tool_wrapper(
    fn: Callable[..., Any],
    *,
    tool_name: str,
    default_compact: bool = False,
    has_output_schema: bool = False,
    wrap_output: bool = False,
    before_call: Callable[[Context | None, str], Awaitable[None]] | None = None,
    after_call: Callable[[Context | None, str, Any], Any] | None = None,
) -> Callable[..., Any]:
    @wraps(fn)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        mcp_ctx = kwargs.pop("sarcinator_mcp_ctx", None)
        if before_call is not None:
            await before_call(mcp_ctx, tool_name)
        try:
            result = fn(*args, **kwargs)
        except (SarcinatorError, ValueError) as exc:
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc
        if after_call is not None:
            result = after_call(mcp_ctx, tool_name, result)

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

    orig_sig = inspect.signature(fn, eval_str=True)
    ctx_param = inspect.Parameter(
        "sarcinator_mcp_ctx",
        inspect.Parameter.KEYWORD_ONLY,
        default=None,
        annotation=Context,
    )
    wrapped.__signature__ = orig_sig.replace(  # type: ignore[attr-defined]
        parameters=[*orig_sig.parameters.values(), ctx_param]
    )
    wrapped.__annotations__ = {
        **get_type_hints(fn, include_extras=True),
        "sarcinator_mcp_ctx": Context,
    }
    return wrapped


def create_mcp_server(
    ctx: ProjectContext | None = None,
    *,
    role: str = "admin",
    agent_id: str | None = None,
    pinned: bool | None = None,
) -> MCPServer:
    """Create an MCPServer instance exposing only tools permitted for `role`."""
    resolved_agent = agent_id or f"mcp:{role}"
    gw = WorkbenchGateway(ctx, role=role, agent_id=resolved_agent)
    pinned_at_startup = (ctx is not None) if pinned is None else pinned
    roots_dirty = not pinned_at_startup
    last_roots: tuple[Path, ...] | None = None
    explicitly_bound_root: Path | None = None

    async def _maybe_bind_from_roots(mcp_ctx: Context | None, tool_name: str) -> None:
        nonlocal roots_dirty, last_roots, explicitly_bound_root
        if pinned_at_startup:
            return
        if tool_name in ("project_open", "project_init"):
            roots_dirty = False
            return
        if mcp_ctx is None:
            return
        if gw.current_ctx is not None and not roots_dirty and tool_name != "project_info":
            return
        roots_dirty = False
        try:
            session = mcp_ctx.session
            caps = getattr(session, "client_capabilities", None)
        except Exception:
            return
        if session is None or caps is None or getattr(caps, "roots", None) is None:
            return
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                roots_res = await session.list_roots()
        except Exception:
            return

        cur_roots_list: list[Path] = []
        detected: dict[Path, Path] = {}
        for root in getattr(roots_res, "roots", []) or []:
            local = _file_uri_to_path(getattr(root, "uri", ""))
            if local is None or not local.exists():
                continue
            resolved_local = local.resolve()
            cur_roots_list.append(resolved_local)
            try:
                proj_root = find_project_root(resolved_local)
            except ProjectNotFoundError:
                continue
            detected[proj_root] = proj_root

        cur_roots = tuple(cur_roots_list)
        if cur_roots != last_roots:
            explicitly_bound_root = None
            last_roots = cur_roots

        if explicitly_bound_root is not None:
            return

        if len(detected) == 1:
            only_root = next(iter(detected.values()))
            if gw.current_ctx is None or gw.current_ctx.root != only_root:
                try:
                    gw.project_open(str(only_root))
                except SarcinatorError:
                    pass
        elif cur_roots and gw.current_ctx is not None and gw.current_ctx.root not in detected:
            prev = gw.current_ctx
            gw.ctx = None
            prev.close()

    def _after_tool_call(_mcp_ctx: Context | None, tool_name: str, result: Any) -> Any:
        nonlocal explicitly_bound_root
        if not pinned_at_startup and tool_name in ("project_open", "project_init"):
            explicitly_bound_root = (
                gw.current_ctx.root if gw.current_ctx is not None else None
            )
        if (
            tool_name == "project_info"
            and isinstance(result, dict)
            and result.get("project") is None
            and last_roots
        ):
            result["client_roots"] = [str(p) for p in last_roots]
            result["status"] = "unbound"
        return result

    if gw.current_ctx is not None:
        header = (
            f"Sarcinator translation workbench ({gw.ctx.config.source_lang} -> "
            f"{gw.ctx.config.target_lang}, root={gw.ctx.root}). "
        )
    else:
        header = (
            "Sarcinator translation workbench (no initial project bound — auto-detects from MCP "
            "workspace roots, or call project_open(path) / project_init(path, source_lang, target_lang)). "
        )

    instructions = (
        header
        + f"Active role: {gw.policy.role}. Only tools permitted for this role are exposed. "
        "Workflow: verify project_info() or bind with project_open(path), start with "
        "session_resume(compact=True), read windows/terms with unit_window(..., compact=True) "
        "and term_scan(..., compact=True), write via unit_put / unit_put_batch / term_put_batch "
        "(pass project_root=... to guard against writing to the wrong workspace), and save checkpoints "
        "with summary_put(kind='handoff'). Read MCP resource 'sarcinator://skill' "
        "(and 'sarcinator://skill/cli-and-tools') for full usage instructions."
    )
    server = MCPServer(
        name=f"sarcinator-{gw.policy.role}",
        title=f"Sarcinator ({gw.policy.role})",
        instructions=instructions,
        log_level="WARNING",
    )

    async def _on_roots_changed(_params: NotificationParams) -> None:
        nonlocal roots_dirty
        if not pinned_at_startup:
            roots_dirty = True

    server._lowlevel_server.add_notification_handler(
        "notifications/roots/list_changed", NotificationParams, _on_roots_changed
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
                tool_name=tool.name,
                default_compact=default_compact,
                has_output_schema=fn_meta.output_schema is not None,
                wrap_output=fn_meta.wrap_output,
                before_call=_maybe_bind_from_roots,
                after_call=_after_tool_call,
            ),
            name=tool.name,
            description=tool.description,
        )

    return server


def run_mcp_server(
    ctx: ProjectContext | None = None,
    *,
    role: str = "admin",
    agent_id: str | None = None,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8000,
    pinned: bool | None = None,
) -> None:
    """Start the role-scoped MCP server."""
    server = create_mcp_server(ctx, role=role, agent_id=agent_id, pinned=pinned)
    if transport == "stdio":
        server.run(transport="stdio")
    elif transport == "streamable-http":
        server.run(transport="streamable-http", host=host, port=port)
    elif transport == "sse":
        server.run(transport="sse", host=host, port=port)
    else:
        raise ValueError(f"Unsupported MCP transport: {transport!r}")
