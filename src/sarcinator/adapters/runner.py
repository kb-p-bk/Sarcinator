"""Optional API-key tool-calling runner over Sarcinator's role-scoped gateway."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from sarcinator.config import ProjectContext
from sarcinator.errors import SarcinatorError, ValidationError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.tool_registry import RegisteredTool, build_gateway_tools


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Normalized tool invocation emitted by an LLM provider."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class LLMResponse:
    """Normalized response from an LLM provider."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RunnerResult:
    """Summary of an AgentRunner execution."""

    role: str
    agent_id: str
    steps: int
    stopped_reason: str  # "completed" | "max_steps"
    final_text: str
    tool_calls_made: list[dict[str, Any]] = field(default_factory=list)
    usage: list[dict[str, Any]] = field(default_factory=list)


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for pluggable LLM API clients."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[RegisteredTool],
        system_prompt: str,
    ) -> LLMResponse:
        """Send conversation messages + tool schemas and return a normalized LLMResponse."""
        ...


def _post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    timeout: float = 120.0,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise SarcinatorError(f"LLM API HTTP {exc.code} from {url}: {err_body}") from exc
    except urllib.error.URLError as exc:
        raise SarcinatorError(f"LLM API connection error for {url}: {exc.reason}") from exc


def _parse_args_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    raise ValidationError(f"Tool arguments must be a JSON object, got {raw!r}")


class OpenAICompatibleClient:
    """Client for OpenAI Chat Completions and compatible APIs (OpenRouter, Ollama, Gemini, vLLM)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.timeout = timeout

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[RegisteredTool],
        system_prompt: str,
    ) -> LLMResponse:
        wire_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            role = msg["role"]
            if role == "assistant":
                entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.get("content") or None,
                }
                if msg.get("tool_calls"):
                    entry["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                            },
                        }
                        for tc in msg["tool_calls"]
                    ]
                wire_messages.append(entry)
            elif role == "tool":
                wire_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg["tool_call_id"],
                        "content": msg["content"],
                    }
                )
            else:
                wire_messages.append({"role": role, "content": msg.get("content", "")})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": wire_messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]

        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        raw = _post_json(
            f"{self.base_url}/chat/completions",
            payload,
            headers,
            timeout=self.timeout,
        )
        choices = raw.get("choices") or []
        if not choices:
            raise SarcinatorError(f"LLM API returned no choices: {raw}")
        message = choices[0].get("message", {})
        parsed_calls: list[ToolCall] = []
        for idx, tc in enumerate(message.get("tool_calls") or []):
            fn_obj = tc.get("function") or {}
            parsed_calls.append(
                ToolCall(
                    id=str(tc.get("id") or f"call_{idx}"),
                    name=str(fn_obj.get("name", "")),
                    arguments=_parse_args_json(fn_obj.get("arguments", {})),
                )
            )
        return LLMResponse(
            content=str(message.get("content") or ""),
            tool_calls=parsed_calls,
            usage=dict(raw.get("usage") or {}),
            raw=raw,
        )


class AnthropicClient:
    """Client for the Anthropic Messages API (`/v1/messages`)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        max_tokens: int = 4096,
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[RegisteredTool],
        system_prompt: str,
    ) -> LLMResponse:
        wire_messages: list[dict[str, Any]] = []
        pending_tool_results: list[dict[str, Any]] = []

        def _flush_tool_results() -> None:
            if pending_tool_results:
                wire_messages.append({"role": "user", "content": list(pending_tool_results)})
                pending_tool_results.clear()

        for msg in messages:
            role = msg["role"]
            if role == "tool":
                pending_tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": msg["tool_call_id"],
                        "content": msg["content"],
                    }
                )
                continue
            _flush_tool_results()
            if role == "assistant":
                blocks: list[dict[str, Any]] = []
                if msg.get("content"):
                    blocks.append({"type": "text", "text": msg["content"]})
                for tc in msg.get("tool_calls") or []:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc["id"],
                            "name": tc["name"],
                            "input": tc.get("arguments", {}),
                        }
                    )
                wire_messages.append({"role": "assistant", "content": blocks})
            else:
                wire_messages.append({"role": "user", "content": msg.get("content", "")})
        _flush_tool_results()

        payload: dict[str, Any] = {
            "model": self.model,
            "system": system_prompt,
            "messages": wire_messages,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                }
                for t in tools
            ]

        raw = _post_json(
            f"{self.base_url}/v1/messages",
            payload,
            {
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            timeout=self.timeout,
        )
        text_parts: list[str] = []
        parsed_calls: list[ToolCall] = []
        for block in raw.get("content") or []:
            btype = block.get("type")
            if btype == "text":
                text_parts.append(str(block.get("text", "")))
            elif btype == "tool_use":
                parsed_calls.append(
                    ToolCall(
                        id=str(block.get("id", "")),
                        name=str(block.get("name", "")),
                        arguments=dict(block.get("input") or {}),
                    )
                )
        return LLMResponse(
            content="\n".join(p for p in text_parts if p),
            tool_calls=parsed_calls,
            usage=dict(raw.get("usage") or {}),
            raw=raw,
        )


class GeminiClient:
    """Client for the Gemini Developer REST API (`generateContent`)."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.timeout = timeout

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[RegisteredTool],
        system_prompt: str,
    ) -> LLMResponse:
        contents: list[dict[str, Any]] = []
        pending_tool_parts: list[dict[str, Any]] = []

        def _flush_tool_parts() -> None:
            if pending_tool_parts:
                contents.append({"role": "user", "parts": list(pending_tool_parts)})
                pending_tool_parts.clear()

        for msg in messages:
            role = msg["role"]
            if role == "tool":
                pending_tool_parts.append(
                    {
                        "functionResponse": {
                            "name": msg["name"],
                            "response": {"result": json.loads(msg["content"])},
                        }
                    }
                )
                continue
            _flush_tool_parts()
            if role == "assistant":
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": msg["content"]})
                for tc in msg.get("tool_calls") or []:
                    parts.append(
                        {
                            "functionCall": {
                                "name": tc["name"],
                                "args": tc.get("arguments", {}),
                            }
                        }
                    )
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [{"text": msg.get("content", "")}]})
        _flush_tool_parts()

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": self.temperature},
        }
        if tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parametersJsonSchema": t.parameters,
                        }
                        for t in tools
                    ]
                }
            ]

        raw = _post_json(
            f"{self.base_url}/models/{self.model}:generateContent",
            payload,
            {"x-goog-api-key": self.api_key},
            timeout=self.timeout,
        )
        candidates = raw.get("candidates") or []
        if not candidates:
            raise SarcinatorError(f"Gemini API returned no candidates: {raw}")
        parts = candidates[0].get("content", {}).get("parts") or []
        text_parts: list[str] = []
        parsed_calls: list[ToolCall] = []
        for idx, part in enumerate(parts):
            if "text" in part:
                text_parts.append(str(part["text"]))
            elif "functionCall" in part:
                fc = part["functionCall"]
                parsed_calls.append(
                    ToolCall(
                        id=f"gemini_call_{idx}",
                        name=str(fc.get("name", "")),
                        arguments=dict(fc.get("args") or {}),
                    )
                )
        return LLMResponse(
            content="\n".join(p for p in text_parts if p),
            tool_calls=parsed_calls,
            usage=dict(raw.get("usageMetadata") or {}),
            raw=raw,
        )


def create_llm_client(
    provider: str = "openai",
    *,
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
    temperature: float = 0.2,
    timeout: float = 120.0,
) -> LLMClient:
    """Instantiate an LLMClient for `openai` (compatible), `anthropic`, or `gemini`."""
    clean_provider = provider.strip().lower()
    if clean_provider not in ("openai", "anthropic", "gemini"):
        raise ValidationError(
            f"Unsupported provider {provider!r}; choose 'openai', 'anthropic', or 'gemini'"
        )

    env_map = {
        "openai": ("SARCINATOR_API_KEY", "OPENAI_API_KEY"),
        "anthropic": ("SARCINATOR_API_KEY", "ANTHROPIC_API_KEY"),
        "gemini": ("SARCINATOR_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    }
    resolved_key = api_key or ""
    if not resolved_key:
        for env_name in env_map[clean_provider]:
            val = os.environ.get(env_name, "").strip()
            if val:
                resolved_key = val
                break

    if not resolved_key and not (clean_provider == "openai" and base_url):
        raise ValidationError(
            f"Missing API key for provider {clean_provider!r}; pass --api-key or set "
            f"{' / '.join(env_map[clean_provider])}"
        )

    if clean_provider == "openai":
        return OpenAICompatibleClient(
            model=model,
            api_key=resolved_key,
            base_url=base_url or "https://api.openai.com/v1",
            temperature=temperature,
            timeout=timeout,
        )
    if clean_provider == "anthropic":
        return AnthropicClient(
            model=model,
            api_key=resolved_key,
            base_url=base_url or "https://api.anthropic.com",
            temperature=temperature,
            timeout=timeout,
        )
    return GeminiClient(
        model=model,
        api_key=resolved_key,
        base_url=base_url or "https://generativelanguage.googleapis.com/v1beta",
        temperature=temperature,
        timeout=timeout,
    )


def default_system_prompt(ctx: ProjectContext, role: str, tools: list[RegisteredTool]) -> str:
    """Build a concise role-scoped system prompt for AgentRunner."""
    tool_names = ", ".join(t.name for t in tools)
    return (
        f"You are operating the Sarcinator translation workbench for project "
        f"{ctx.config.project_name!r} ({ctx.config.source_lang} -> {ctx.config.target_lang}).\n"
        f"Active role: {role!r}.\n"
        f"Available tools: {tool_names}.\n"
        "Use the provided tools directly to inspect context windows, scan glossary/entities, "
        "search units or summaries, update translations/flags, or record notes as instructed. "
        "When the task is complete, summarize what you changed clearly and stop."
    )


class AgentRunner:
    """Composable, role-scoped tool-calling loop over WorkbenchGateway."""

    def __init__(
        self,
        ctx: ProjectContext,
        client: LLMClient,
        *,
        role: str = "admin",
        agent_id: str | None = None,
        system_prompt: str | None = None,
        max_steps: int = 25,
        on_step: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if max_steps <= 0:
            raise ValidationError("max_steps must be >= 1")
        self.ctx = ctx
        self.client = client
        self.agent_id = agent_id or f"runner:{role}"
        self.gateway = WorkbenchGateway(ctx, role=role, agent_id=self.agent_id)
        self.tools = build_gateway_tools(self.gateway)
        self.tools_by_name = {t.name: t for t in self.tools}
        self.system_prompt = system_prompt or default_system_prompt(
            ctx, self.gateway.policy.role, self.tools
        )
        self.max_steps = max_steps
        self.on_step = on_step

    def run(self, task: str) -> RunnerResult:
        """Execute a user-defined task using only the role-permitted tools."""
        if not task.strip():
            raise ValidationError("Task prompt must be non-empty")

        messages: list[dict[str, Any]] = [{"role": "user", "content": task}]
        tool_calls_made: list[dict[str, Any]] = []
        usage_log: list[dict[str, Any]] = []

        for step in range(1, self.max_steps + 1):
            resp = self.client.complete(messages, self.tools, self.system_prompt)
            if resp.usage:
                usage_log.append(resp.usage)

            if not resp.tool_calls:
                return RunnerResult(
                    role=self.gateway.policy.role,
                    agent_id=self.agent_id,
                    steps=step,
                    stopped_reason="completed",
                    final_text=resp.content,
                    tool_calls_made=tool_calls_made,
                    usage=usage_log,
                )

            messages.append(
                {
                    "role": "assistant",
                    "content": resp.content,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in resp.tool_calls
                    ],
                }
            )

            for tc in resp.tool_calls:
                tool = self.tools_by_name.get(tc.name)
                if tool is None:
                    result_obj: Any = {
                        "error": "PermissionDeniedError",
                        "message": (
                            f"Tool {tc.name!r} is not available for role {self.gateway.policy.role!r}"
                        ),
                    }
                    ok = False
                else:
                    try:
                        result_obj = tool.call(tc.arguments)
                        ok = True
                    except (SarcinatorError, ValueError, TypeError) as exc:
                        result_obj = {"error": type(exc).__name__, "message": str(exc)}
                        ok = False

                record = {
                    "step": step,
                    "tool": tc.name,
                    "arguments": tc.arguments,
                    "ok": ok,
                }
                tool_calls_made.append(record)
                if self.on_step is not None:
                    self.on_step({**record, "result": result_obj})

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(result_obj, ensure_ascii=False),
                    }
                )

        return RunnerResult(
            role=self.gateway.policy.role,
            agent_id=self.agent_id,
            steps=self.max_steps,
            stopped_reason="max_steps",
            final_text="",
            tool_calls_made=tool_calls_made,
            usage=usage_log,
        )
