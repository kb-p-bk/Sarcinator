"""Tests for the optional API-key runner, provider wire adapters, and CLI `run`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sarcinator.adapters.cli import main as cli_main
from sarcinator.adapters.runner import (
    AgentRunner,
    AnthropicClient,
    GeminiClient,
    LLMResponse,
    OpenAICompatibleClient,
    ToolCall,
    create_llm_client,
)
from sarcinator.config import init_project
from sarcinator.errors import ValidationError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.tool_registry import RegisteredTool


class _ScriptedClient:
    """Deterministic mock LLMClient replaying a queue of LLMResponses."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[RegisteredTool],
        system_prompt: str,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "tool_names": [t.name for t in tools],
                "system_prompt": system_prompt,
            }
        )
        if not self._responses:
            return LLMResponse(content="Done.")
        return self._responses.pop(0)


def test_agent_runner_multi_role_loop_and_guardrails(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    admin = WorkbenchGateway(ctx, role="admin")
    admin.unit_import(
        {
            "scope": {"slug": "ch01", "title": "Chapter 1"},
            "units": [{"source_text": "勇者が剣を抜いた。", "target_text": "Old draft"}],
        }
    )
    admin.term_put(source_term="勇者", target_term="Hero")

    # 1. Lookahead pass: sees only lookahead tools; disallowed tool call is cleanly returned as error
    la_client = _ScriptedClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(id="c1", name="unit_get", arguments={"unit_id": "ch01.u0001"}),
                    ToolCall(
                        id="c2",
                        name="unit_put",
                        arguments={"unit_id": "ch01.u0001", "target_text": "Nope"},
                    ),
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="c3",
                        name="summary_put",
                        arguments={
                            "kind": "lookahead",
                            "title": "Ch1",
                            "content": "Hero draws the sword.",
                        },
                    )
                ]
            ),
            LLMResponse(content="Lookahead summary written.", usage={"total_tokens": 42}),
        ]
    )
    la_res = AgentRunner(ctx, la_client, role="lookahead", max_steps=5).run("Summarize ch01.")
    assert la_res.stopped_reason == "completed"
    assert la_res.steps == 3
    assert la_res.final_text == "Lookahead summary written."
    assert "unit_put" not in la_client.calls[0]["tool_names"]
    assert la_res.tool_calls_made[0]["ok"] is True
    assert la_res.tool_calls_made[1]["ok"] is False  # unit_put rejected for lookahead

    # Verify unit_get tool response stripped target_text for lookahead
    second_turn_msgs = la_client.calls[1]["messages"]
    tool_msg_u1 = json.loads(second_turn_msgs[2]["content"])
    assert tool_msg_u1["target_text"] == ""
    assert (tmp_path / "exports" / "summaries.md").is_file()

    # 2. Translator pass: scans term & writes translation + flags
    tr_client = _ScriptedClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(id="t1", name="term_scan", arguments={"unit_id": "ch01.u0001"}),
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="t2",
                        name="unit_put",
                        arguments={
                            "unit_id": "ch01.u0001",
                            "target_text": "The Hero drew the sword.",
                            "set_flags": ["translated", "needs_revisit"],
                        },
                    )
                ]
            ),
            LLMResponse(content="Translated ch01.u0001."),
        ]
    )
    tr_res = AgentRunner(ctx, tr_client, role="translator").run("Translate ch01.u0001.")
    assert tr_res.stopped_reason == "completed"
    updated = admin.unit_get("ch01.u0001")
    assert updated["target_text"] == "The Hero drew the sword."
    assert "needs_revisit" in updated["flags"]


def test_agent_runner_max_steps(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    infinite_tool_client = _ScriptedClient(
        [
            LLMResponse(tool_calls=[ToolCall(id="x1", name="project_info", arguments={})]),
            LLMResponse(tool_calls=[ToolCall(id="x2", name="project_info", arguments={})]),
        ]
    )
    res = AgentRunner(ctx, infinite_tool_client, max_steps=2).run("Loop.")
    assert res.stopped_reason == "max_steps"
    assert res.steps == 2


def test_provider_wire_formatting_and_client_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    tools = AgentRunner(ctx, _ScriptedClient([]), role="lookahead").tools
    sample_msgs = [
        {"role": "user", "content": "Inspect unit"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "tc_1", "name": "project_info", "arguments": {}}],
        },
        {
            "role": "tool",
            "tool_call_id": "tc_1",
            "name": "project_info",
            "content": '{"ok": true}',
        },
    ]

    captured: list[dict[str, Any]] = []

    def _fake_post(url: str, payload: dict[str, Any], headers: dict[str, str], **_: Any) -> dict[str, Any]:
        captured.append({"url": url, "payload": payload, "headers": headers})
        if "chat/completions" in url:
            return {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "oa_1",
                                    "function": {"name": "project_info", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ],
                "usage": {"total_tokens": 10},
            }
        if "messages" in url:
            return {
                "content": [
                    {"type": "text", "text": "Checking."},
                    {"type": "tool_use", "id": "an_1", "name": "project_info", "input": {}},
                ],
                "usage": {"input_tokens": 5},
            }
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "project_info", "args": {}}},
                        ]
                    }
                }
            ],
            "usageMetadata": {"totalTokenCount": 7},
        }

    monkeypatch.setattr("sarcinator.adapters.runner._post_json", _fake_post)

    oa = OpenAICompatibleClient(model="gpt-4.1-mini", api_key="k1")
    r_oa = oa.complete(sample_msgs, tools, "sys")
    assert r_oa.tool_calls[0].name == "project_info"
    assert captured[-1]["headers"]["Authorization"] == "Bearer k1"

    an = AnthropicClient(model="claude-sonnet-4-5", api_key="k2")
    r_an = an.complete(sample_msgs, tools, "sys")
    assert r_an.tool_calls[0].id == "an_1"
    assert captured[-1]["headers"]["x-api-key"] == "k2"

    gm = GeminiClient(model="gemini-2.5-flash", api_key="k3")
    r_gm = gm.complete(sample_msgs, tools, "sys")
    assert r_gm.tool_calls[0].name == "project_info"
    assert captured[-1]["headers"]["x-goog-api-key"] == "k3"

    # Factory env resolution & local base-url allowance
    monkeypatch.delenv("SARCINATOR_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValidationError, match="Missing API key"):
        create_llm_client("openai", model="gpt-4.1-mini")

    local_client = create_llm_client(
        "openai", model="qwen2.5", base_url="http://localhost:11434/v1"
    )
    assert isinstance(local_client, OpenAICompatibleClient)

    monkeypatch.setenv("SARCINATOR_API_KEY", "env-secret")
    assert isinstance(create_llm_client("gemini", model="gemini-2.5-flash"), GeminiClient)


def test_cli_run_subcommand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: object
) -> None:
    init_project(tmp_path, source_lang="ja", target_lang="en")

    def _fake_post(url: str, payload: dict[str, Any], headers: dict[str, str], **_: Any) -> dict[str, Any]:
        return {
            "choices": [{"message": {"content": "All done from CLI."}}],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr("sarcinator.adapters.runner._post_json", _fake_post)
    rc = cli_main(
        [
            "--project",
            str(tmp_path),
            "--role",
            "translator",
            "--json",
            "run",
            "--provider",
            "openai",
            "--model",
            "gpt-4.1-mini",
            "--api-key",
            "test-key",
            "--task",
            "Say hello",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert out["role"] == "translator"
    assert out["stopped_reason"] == "completed"
    assert out["final_text"] == "All done from CLI."
