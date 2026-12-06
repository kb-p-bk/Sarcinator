"""Tests for RolePolicy capability enforcement and WorkbenchGateway."""

from __future__ import annotations

from pathlib import Path

import pytest

from sarcinator.config import init_project
from sarcinator.errors import PermissionDeniedError
from sarcinator.gateway import WorkbenchGateway


def test_role_isolation_lookahead_translator_editor(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en", export_mode="on_write")
    admin = WorkbenchGateway(ctx, role="admin", agent_id="setup")

    admin.unit_import(
        {
            "scope": {"slug": "ch01", "title": "Chapter 1"},
            "units": [
                {"source_text": "魔法学院の門。", "target_text": "Gate of the Magic Academy.", "notes": "Draft note"},
                {"source_text": "扉が開く。"},
            ],
        }
    )

    # 1. Lookahead role: reads source only, writes summaries/entities, cannot touch translations
    lookahead = WorkbenchGateway(ctx, role="lookahead", agent_id="lookahead-1")
    u1_la = lookahead.unit_get("ch01.u0001")
    assert u1_la["source_text"] == "魔法学院の門。"
    assert u1_la["target_text"] == ""
    assert u1_la["notes"] == ""

    assert lookahead.search_units("Academy") == []
    assert len(lookahead.search_units("魔法学院")) == 1

    lookahead.summary_put(kind="lookahead", title="Ch1 Lookahead", content="They enter the academy.")
    assert (tmp_path / "exports" / "summaries.md").is_file()

    with pytest.raises(PermissionDeniedError):
        lookahead.unit_put("ch01.u0002", target_text="Should be blocked")
    with pytest.raises(PermissionDeniedError):
        lookahead.term_put(source_term="魔法学院", target_term="Magic Academy")

    # 2. Translator role: translates drafts & sets revisit flags, cannot lock or overwrite locked
    translator = WorkbenchGateway(ctx, role="translator", agent_id="tr-1")
    u2 = translator.unit_put(
        "ch01.u0002",
        target_text="The door opens.",
        set_flags=["translated", "needs_revisit"],
    )
    assert u2["status"] == "draft"
    assert "needs_revisit" in u2["flags"]

    with pytest.raises(PermissionDeniedError):
        translator.unit_flag(["ch01.u0002"], set_flags=["locked"])
    with pytest.raises(PermissionDeniedError):
        translator.unit_put("ch01.u0002", target_text="Locked?", status="locked")
    with pytest.raises(PermissionDeniedError):
        translator.term_lock("魔法学院")

    # 3. Editor role: locks units & glossary terms, can overwrite locked units and revert
    editor = WorkbenchGateway(ctx, role="editor", agent_id="ed-1")
    editor.unit_put(
        "ch01.u0002",
        target_text="The door swings open.",
        status="locked",
        set_flags=["reviewed", "locked"],
        clear_flags=["needs_revisit"],
    )
    with pytest.raises(PermissionDeniedError):
        translator.unit_put("ch01.u0002", target_text="Translator overwrite")

    editor.term_put(source_term="魔法学院", target_term="Magic Academy", locked=True)
    with pytest.raises(PermissionDeniedError):
        translator.term_put(source_term="魔法学院", target_term="Sorcery School")

    # Auto-export reflected latest editor update
    target_md = (tmp_path / "exports" / "target" / "ch01.md").read_text(encoding="utf-8")
    assert "The door swings open." in target_md
