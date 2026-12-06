"""Tests for the optional LiteLLM/OpenAI-compat runner and embedding providers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sarcinator.adapters.cli import main as cli_main
from sarcinator.adapters.runner import (
    AgentRunner,
    LLMResponse,
    LiteLLMClient,
    OpenAICompatibleClient,
    ToolCall,
    create_llm_client,
)
from sarcinator.config import init_project
from sarcinator.errors import PermissionDeniedError, SarcinatorError, ValidationError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.services.embeddings import (
    LiteLLMEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    create_embedding_provider,
)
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
    assert la_res.tool_calls_made[1]["ok"] is False

    second_turn_msgs = la_client.calls[1]["messages"]
    tool_msg_u1 = json.loads(second_turn_msgs[2]["content"])
    assert tool_msg_u1["target_text"] == ""
    assert (tmp_path / "exports" / "summaries.md").is_file()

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


def test_litellm_and_openai_compat_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import litellm

    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    tools = AgentRunner(ctx, _ScriptedClient([]), role="lookahead").tools
    sample_msgs = [{"role": "user", "content": "Inspect unit"}]

    litellm_calls: list[dict[str, Any]] = []

    def _fake_completion(**kwargs: Any) -> dict[str, Any]:
        litellm_calls.append(kwargs)
        return {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "lt_1",
                                "function": {"name": "project_info", "arguments": "{}"},
                            }
                        ],
                    }
                }
            ],
            "usage": {"total_tokens": 11},
        }

    monkeypatch.setattr(litellm, "completion", _fake_completion)

    client_lt = create_llm_client("auto", model="anthropic/claude-sonnet-4-5", api_key="sk-test")
    assert isinstance(client_lt, LiteLLMClient)
    r_lt = client_lt.complete(sample_msgs, tools, "sys")
    assert r_lt.tool_calls[0].name == "project_info"
    assert litellm_calls[0]["model"] == "anthropic/claude-sonnet-4-5"
    assert litellm_calls[0]["api_key"] == "sk-test"

    # Zero-dep OpenAI-compatible client
    captured: list[dict[str, Any]] = []

    def _fake_post(url: str, payload: dict[str, Any], headers: dict[str, str], **_: Any) -> dict[str, Any]:
        captured.append({"url": url, "payload": payload, "headers": headers})
        return {
            "choices": [{"message": {"content": "OK"}}],
            "usage": {"total_tokens": 5},
        }

    monkeypatch.setattr("sarcinator.adapters.runner._post_json", _fake_post)
    client_oa = create_llm_client("openai-compat", model="gpt-4.1-mini", api_key="k1")
    assert isinstance(client_oa, OpenAICompatibleClient)
    assert client_oa.complete(sample_msgs, tools, "sys").content == "OK"
    assert captured[0]["headers"]["Authorization"] == "Bearer k1"

    # Simulated absence of litellm triggers clean fallback / actionable error
    monkeypatch.setattr("sarcinator.adapters.runner._litellm_available", lambda: False)
    monkeypatch.delenv("SARCINATOR_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SarcinatorError, match="sarcinator\\[llm\\]"):
        create_llm_client("litellm", model="anthropic/claude-sonnet-4-5")
    with pytest.raises(ValidationError, match="Missing API key"):
        create_llm_client("auto", model="gpt-4.1-mini")
    local_fb = create_llm_client(
        "auto", model="qwen2.5", base_url="http://localhost:11434/v1"
    )
    assert isinstance(local_fb, OpenAICompatibleClient)


def test_litellm_embedding_provider_and_cli_semantic_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: object
) -> None:
    import litellm

    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    admin = WorkbenchGateway(ctx, role="admin")
    admin.unit_import(
        {
            "scope": {"slug": "ch01"},
            "units": [
                {"source_text": "魔法の剣", "target_text": "Magic Sword"},
                {"source_text": "静かな森", "target_text": "Quiet Forest"},
            ],
        }
    )

    def _fake_embed(**kwargs: Any) -> dict[str, Any]:
        out = []
        for txt in kwargs["input"]:
            if "魔法" in txt or "sword" in txt.lower():
                out.append({"embedding": [1.0, 0.0]})
            else:
                out.append({"embedding": [0.0, 1.0]})
        return {"data": out}

    monkeypatch.setattr(litellm, "embedding", _fake_embed)

    emb_provider = create_embedding_provider("litellm", model="text-embedding-3-small")
    assert isinstance(emb_provider, LiteLLMEmbeddingProvider)
    assert isinstance(
        create_embedding_provider("openai-compat", model="nomic-embed-text", base_url="http://localhost:11434/v1"),
        OpenAICompatibleEmbeddingProvider,
    )

    # Lookahead cannot index target_text
    la = WorkbenchGateway(ctx, role="lookahead")
    with pytest.raises(PermissionDeniedError):
        la.search_index(emb_provider, entity_type="unit", field="target_text")

    assert cli_main(
        [
            "--project",
            str(tmp_path),
            "--json",
            "search",
            "index",
            "--provider",
            "litellm",
            "--model",
            "text-embedding-3-small",
        ]
    ) == 0
    idx_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert idx_out["indexed"] == 2

    assert cli_main(
        [
            "--project",
            str(tmp_path),
            "--role",
            "lookahead",
            "--json",
            "search",
            "semantic",
            "sword",
            "--provider",
            "litellm",
            "--model",
            "text-embedding-3-small",
        ]
    ) == 0
    sem_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert sem_out[0]["item"]["id"] == "ch01.u0001"
    assert sem_out[0]["item"]["target_text"] == ""  # lookahead target isolation preserved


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
            "openai-compat",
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
