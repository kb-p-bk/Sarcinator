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


def test_session_resume_handoff_and_role_redaction(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="la", target_lang="en")
    admin = WorkbenchGateway(ctx, role="admin")

    # Zero-unit resume works cleanly
    admin.summary_put(kind="style", title="Tone", content="Formal classical prose.")
    empty_resume = admin.session_resume()
    assert empty_resume["next_unit"] is None
    assert empty_resume["next_window"] is None
    assert empty_resume["window_terms"] is None
    assert len(empty_resume["summaries"]["style"]) == 1

    # Import 4 units and edit [1], then [4] out-of-order
    admin.unit_import(
        {
            "scope": {"slug": "brutus", "title": "Brutus"},
            "units": [
                {"source_text": "[1] Opening sentence."},
                {"source_text": "[2] Cum consul essem."},
                {"source_text": "[3] Third sentence."},
                {"source_text": "[4] Later section."},
            ],
        }
    )
    admin.term_put(source_term="consul", aliases=["consul*"], target_term="consul")
    admin.summary_put(
        kind="handoff",
        scope="brutus",
        title="Handoff",
        content="Translated [1] and [4]; next is [2].",
    )
    admin.summary_put(kind="recap", scope="brutus", title="Recap", content="Cicero mourns Hortensius.")
    admin.summary_put(kind="lookahead", scope="brutus", title="Ahead", content="Dialogue opens.")

    tr = WorkbenchGateway(ctx, role="translator", agent_id="tr-1")
    tr.unit_put("brutus.u0001", target_text="[1] Opening.", set_flags=["translated"])
    tr.unit_put(
        "brutus.u0004",
        target_text="[4] Later draft.",
        notes="Check tone",
        set_flags=["translated", "needs_revisit"],
    )

    res = tr.session_resume(scope="brutus", window_before=1, window_after=2, recent_limit=2)
    assert res["counts"]["units"] == 4
    assert res["counts"]["by_flag"]["translated"] == 2
    assert res["counts"]["by_flag"]["needs_revisit"] == 1
    assert len(res["summaries"]["handoff"]) == 1
    assert len(res["summaries"]["style"]) == 1  # global style included
    assert len(res["summaries"]["recap"]) == 1
    assert len(res["summaries"]["lookahead"]) == 1
    assert res["recent_units"][0]["id"] == "brutus.u0004"
    assert res["recent_revisions"][0]["unit_id"] == "brutus.u0004"
    assert [u["id"] for u in res["flagged_units"]] == ["brutus.u0004"]
    assert res["next_unit"]["id"] == "brutus.u0002"
    assert [u["id"] for u in res["next_window"]["before"]] == ["brutus.u0001"]
    assert [u["id"] for u in res["next_window"]["after"]] == ["brutus.u0003", "brutus.u0004"]
    assert res["window_terms"]["terms"][0]["term"]["source_term"] == "consul"

    # Lookahead role gets target_text and revision target values redacted
    la = WorkbenchGateway(ctx, role="lookahead", agent_id="la-1")
    la_res = la.session_resume(scope="brutus", window_before=1, window_after=2, recent_limit=5)
    assert la_res["recent_units"][0]["target_text"] == ""
    assert la_res["next_window"]["before"][0]["target_text"] == ""
    for rev in la_res["recent_revisions"]:
        if rev["field"] in ("target_text", "notes"):
            assert rev["old_value"] is None
            assert rev["new_value"] is None

