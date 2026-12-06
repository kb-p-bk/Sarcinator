"""Tests for unit windowing, flags, revisions, and zero-ingestion memory workflows."""

from __future__ import annotations

from pathlib import Path

import pytest

from sarcinator.config import init_project
from sarcinator.errors import PermissionDeniedError
from sarcinator.services import (
    add_entity_state,
    delete_summary,
    get_entity,
    get_recent_revisions,
    get_unit,
    get_unit_history,
    get_unit_window,
    import_bundle,
    list_entities,
    list_entity_states,
    list_summaries,
    list_units,
    next_unit,
    put_entity,
    put_summary,
    put_term,
    put_unit,
    revert_unit,
    scan_terms,
    set_unit_attrs,
    set_unit_flags,
)


def test_unit_window_queue_flags_and_revisions(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        import_bundle(
            conn,
            [
                {
                    "scope": {"slug": "ch01", "seq": 1},
                    "units": [
                        {"source_text": "一文目。", "target_text": "Sentence 1.", "flags": ["translated"]},
                        {"source_text": "二文目。", "attributes": {"speaker": "Ren"}},
                    ],
                },
                {
                    "scope": {"slug": "ch02", "seq": 2},
                    "units": [
                        {"source_text": "三文目。"},
                        {"source_text": "四文目。"},
                    ],
                },
            ],
        )

        # Next untranslated / missing 'translated' flag
        nxt = next_unit(conn, without_flag="translated")
        assert nxt is not None
        assert nxt.id == "ch01.u0002"

        # Attribute filter
        ren_units = list_units(conn, attr_filters={"speaker": "Ren"})
        assert [u.id for u in ren_units] == ["ch01.u0002"]

        # Cross-scope window with include_target=False
        win = get_unit_window(conn, "ch01.u0002", before=1, after=2, include_target=False)
        assert [u.id for u in win.before] == ["ch01.u0001"]
        assert win.before[0].target_text == ""
        assert win.center.id == "ch01.u0002"
        assert [u.id for u in win.after] == ["ch02.u0001", "ch02.u0002"]

        # Same-scope window stays inside ch01
        win_local = get_unit_window(conn, "ch01.u0002", before=1, after=2, same_scope_only=True)
        assert win_local.after == []

        # Translate, flag, and verify revision history
        updated = put_unit(
            conn,
            "ch01.u0002",
            target_text="Second line.",
            notes="Check tone",
            set_flags=["translated", "needs_revisit"],
            agent_id="translator-1",
            role="translator",
        )
        assert updated.status == "draft"
        assert "needs_revisit" in updated.flags

        flagged = list_units(conn, flag="needs_revisit")
        assert [u.id for u in flagged] == ["ch01.u0002"]

        # Revise and revert target_text
        put_unit(conn, "ch01.u0002", target_text="Revised second line.", clear_flags=["needs_revisit"])
        hist = get_unit_history(conn, "ch01.u0002")
        target_revs = [r for r in hist if r.field == "target_text"]
        assert target_revs[0].old_value == "Second line."
        assert target_revs[0].new_value == "Revised second line."

        reverted = revert_unit(conn, "ch01.u0002", target_revs[0].id, mode="undo")
        assert reverted.target_text == "Second line."

        restored = revert_unit(conn, "ch01.u0002", target_revs[0].id, mode="restore")
        assert restored.target_text == "Revised second line."

        # Attributes update + lock protection
        set_unit_attrs(conn, "ch01.u0002", {"tone": "tense"})
        assert get_unit(conn, "ch01.u0002").attributes["tone"] == "tense"

        set_unit_flags(conn, "ch01.u0002", set_flags=["locked"])
        with pytest.raises(PermissionDeniedError):
            put_unit(conn, "ch01.u0002", target_text="Should fail", force_locked=False)

        forced = put_unit(conn, "ch01.u0002", target_text="Editor override", force_locked=True)
        assert forced.target_text == "Editor override"

        # order_by="updated_at_desc", flags_any, and get_recent_revisions across scope
        put_unit(conn, "ch01.u0001", target_text="Updated first unit.", set_flags=["uncertain_term"])
        recent_u = list_units(conn, scope="ch01", order_by="updated_at_desc")
        assert recent_u[0].id == "ch01.u0001"
        any_flagged = list_units(conn, flags_any=["locked", "uncertain_term"])
        assert {u.id for u in any_flagged} == {"ch01.u0001", "ch01.u0002"}
        recent_revs = get_recent_revisions(conn, scope="ch01", limit=3)
        assert len(recent_revs) == 3
        assert recent_revs[0].unit_id == "ch01.u0001"


def test_zero_ingestion_summaries_entities_and_raw_scan(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        # No scopes or units ingested at all!
        s1 = put_summary(
            conn,
            kind="lookahead",
            title="Arc 1 Foreshadowing",
            content="The silver ring actually belongs to the prince.",
            agent_id="lookahead-bot",
            role="lookahead",
        )
        assert s1.scope_id is None
        assert len(list_summaries(conn, kind="lookahead")) == 1

        ent = put_entity(
            conn,
            canonical_name="エルナ",
            target_name="Erna",
            kind="character",
            aliases=["エルナ姫"],
            voice_notes="Formal royal register in early chapters.",
            traits={"affiliation": "Kingdom"},
        )
        add_entity_state(conn, ent.id, state_notes="Drops royal honorifics after exile.")
        assert get_entity(conn, "エルナ").target_name == "Erna"
        assert len(list_entities(conn, kind="character")) == 1
        assert len(list_entity_states(conn, "エルナ")) == 1

        put_term(
            conn,
            source_term="銀の指輪",
            target_term="Silver Ring",
            category="item",
            usage_notes="Capitalize as proper artifact",
        )
        scan = scan_terms(conn, text="エルナ姫は銀の指輪を握りしめた。")
        assert len(scan["terms"]) == 1
        assert scan["terms"][0]["term"].target_term == "Silver Ring"
        assert len(scan["entities"]) == 1
        assert scan["entities"][0]["entity"].target_name == "Erna"

        delete_summary(conn, s1.id)
        assert list_summaries(conn) == []
