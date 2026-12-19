"""Tests for RolePolicy capability enforcement and WorkbenchGateway."""

from __future__ import annotations

import json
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


def test_batch_put_compact_pagination_and_nonterminal_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = init_project(
        tmp_path,
        source_lang="la",
        target_lang="en",
        export_mode="on_write",
    )
    admin = WorkbenchGateway(ctx, role="admin", agent_id="admin-1")
    admin.flag_define({"name": "needs_notes", "category": "attention", "description": "Needs historical commentary"})
    admin.unit_import(
        {
            "scope": {"slug": "brutus", "title": "Brutus"},
            "units": [
                {"source_text": "[1] First."},
                {"source_text": "[2] Second.", "attributes": {"section": "2"}},
                {"source_text": "[3] Third."},
                {"source_text": "[4] Fourth."},
            ],
        }
    )
    admin.term_put(source_term="consul", aliases=["consul*"], target_term="consul", usage_notes="Roman magistrate")
    admin.term_put(source_term="augur", target_term="augur")

    tr = WorkbenchGateway(ctx, role="translator", agent_id="tr-batch")

    # Track how many times maybe_auto_export runs during a single unit_put_batch call
    orig_export = tr.projector.maybe_auto_export
    export_calls: list[list[str] | None] = []

    def counted_export(conn: object, *, scope_ids: list[str] | None = None, **kwargs: object) -> list[str]:
        export_calls.append(scope_ids)
        return orig_export(conn, scope_ids=scope_ids, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(tr.projector, "maybe_auto_export", counted_export)

    batch_res = tr.unit_put_batch(
        [
            {
                "unit_id": "brutus.u0001",
                "target_text": "[1] First EN.",
                "set_flags": ["translated"],
            },
            {
                "unit_id": "brutus.u0002",
                "target_text": "[2] Second EN.",
                "set_flags": {"translated": True, "needs_notes": True},
            },
            {
                "unit_id": "brutus.u0003",
                "target_text": "[3] Third EN.",
                "set_flags": {"source_typo": {"note": "in quad e -> in qua de"}},
            },
        ]
    )
    assert batch_res["updated"] == 3
    assert len(export_calls) == 1
    assert set(export_calls[0] or []) == {"brutus"}
    assert batch_res["units"][0] == {"id": "brutus.u0001", "seq": 1, "status": "draft", "flags": ["translated"]}
    assert batch_res["units"][2]["flags"] == [{"source_typo": "in quad e -> in qua de"}]

    # Single compact unit_put
    ack = tr.unit_put("brutus.u0001", notes="Checked", compact=True)
    assert set(ack.keys()) == {"id", "seq", "status", "flags"}

    # Paginated compact unit_list
    page1 = tr.unit_list(scope="brutus", compact=True, paginated=True, limit=2, offset=0)
    assert page1["returned"] == 2
    assert page1["total_matching"] == 4
    assert page1["limit"] == 2
    assert page1["offset"] == 0
    assert page1["has_more"] is True
    assert "created_at" not in page1["items"][0]
    assert "scope_id" not in page1["items"][0]
    assert page1["items"][0]["flags"] == ["translated"]

    page2 = tr.unit_list(scope="brutus", compact=True, paginated=True, limit=2, offset=2)
    assert page2["returned"] == 2
    assert page2["total_matching"] == 4
    assert page2["has_more"] is False

    # Paginated compact term_list
    term_page = tr.term_list(compact=True, paginated=True, limit=1)
    assert term_page["returned"] == 1
    assert term_page["has_more"] is True
    assert "created_at" not in term_page["items"][0]

    # session_resume with attention_flags=None surfaces ANY non-terminal flag (needs_notes, source_typo),
    # ignores u0001 (only translated), and honors include_recent=False / include_next_window=False / compact=True
    resume = tr.session_resume(
        scope="brutus",
        attention_flags=None,
        include_recent=False,
        include_next_window=False,
        compact=True,
    )
    assert resume["recent_units"] == []
    assert resume["recent_revisions"] == []
    assert resume["next_unit"] is None
    assert resume["next_window"] is None
    assert resume["window_terms"] is None
    flagged_ids = [u["id"] for u in resume["flagged_units"]]
    assert flagged_ids == ["brutus.u0002", "brutus.u0003"]
    assert "created_at" not in resume["flagged_units"][0]
    # Compact session_resume keeps flagged_units index-only (no source_text / target_text / notes)
    assert "source_text" not in resume["flagged_units"][0]
    assert "target_text" not in resume["flagged_units"][0]
    assert "notes" not in resume["flagged_units"][0]
    assert resume["flagged_units"][0]["attributes"] == {"section": "2"}

    # include_flagged=False skips flagged_units altogether
    resume_no_flagged = tr.session_resume(
        scope="brutus",
        include_recent=False,
        include_flagged=False,
        include_next_window=False,
        compact=True,
    )
    assert resume_no_flagged["flagged_units"] == []

    resume_with_next = tr.session_resume(
        scope="brutus",
        attention_flags=None,
        include_recent=False,
        include_next_window=True,
        window_before=0,
        window_after=0,
        compact=True,
    )
    assert resume_with_next["next_unit"]["id"] == "brutus.u0003"

    # Batch validation is atomic before DB writes: attempting to set locked as translator rejects whole batch
    with pytest.raises(PermissionDeniedError):
        tr.unit_put_batch(
            [
                {"unit_id": "brutus.u0004", "target_text": "Should roll back"},
                {"unit_id": "brutus.u0001", "status": "locked"},
            ]
        )
    assert admin.unit_get("brutus.u0004")["target_text"] == ""

    # Batch glossary upsert (single export + atomic lock enforcement)
    export_calls.clear()
    glossary_calls: list[bool] = []
    monkeypatch.setattr(
        tr.projector,
        "maybe_auto_export",
        lambda conn, *, glossary=False, **kw: glossary_calls.append(glossary) or [],
    )
    tbatch = tr.term_put_batch(
        [
            {"source_term": "consul", "target_term": "consul", "usage_notes": "Updated in batch"},
            {"source_term": "praetor", "target_term": "praetor", "aliases": ["praetor*"]},
        ]
    )
    assert tbatch["updated"] == 2
    assert len(glossary_calls) == 1
    assert glossary_calls[0] is True
    assert "created_at" not in tbatch["terms"][0]
    assert tr.term_get("praetor")["aliases"] == ["praetor*"]

    # Translator cannot lock terms in a batch; entire batch rolls back before writing
    with pytest.raises(PermissionDeniedError):
        tr.term_put_batch(
            [
                {"source_term": "censor", "target_term": "censor"},
                {"source_term": "aedilis", "target_term": "aedile", "locked": True},
            ]
        )
    with pytest.raises(Exception):
        admin.term_get("censor")

    # Compact term_scan (terms + entities) and fields projection on unit_list & unit_window
    admin.entity_put(canonical_name="Cicero", target_name="Cicero", aliases=["Ciceron*"], voice_notes="Orator")
    scan_compact = tr.term_scan(text="consul praetor Ciceronem", compact=True)
    assert len(scan_compact["terms"]) == 2
    t0 = scan_compact["terms"][0]
    assert set(t0.keys()) >= {"id", "source_term", "target_term", "matched_forms", "count"}
    assert "aliases" not in t0
    assert "created_at" not in t0
    assert "locked" not in t0
    e0 = scan_compact["entities"][0]
    assert e0["canonical_name"] == "Cicero"
    assert e0["voice_notes"] == "Orator"
    assert "aliases" not in e0
    assert "traits" not in e0

    proj_list = tr.unit_list(
        scope="brutus", compact=True, paginated=True, fields=["id", "target_text"]
    )
    assert proj_list["items"][0] == {"id": "brutus.u0001", "target_text": "[1] First EN."}
    assert proj_list["items"][3] == {"id": "brutus.u0004"}

    proj_win = tr.unit_window(
        "brutus.u0002", before=1, after=1, compact=True, fields=["id", "seq", "flags"]
    )
    assert proj_win["before"] == [{"id": "brutus.u0001", "seq": 1, "flags": ["translated"]}]
    assert proj_win["center"]["id"] == "brutus.u0002"
    assert "source_text" not in proj_win["center"]

    # Empty batch calls raise ValidationError rather than silently no-oping
    from sarcinator.errors import ValidationError

    with pytest.raises(ValidationError):
        tr.unit_put_batch([])
    with pytest.raises(ValidationError):
        tr.term_put_batch([])

    # Unknown item keys (like 'flags' instead of 'set_flags') are rejected loudly with hints
    with pytest.raises(ValidationError, match="did you mean 'set_flags'"):
        tr.unit_put_batch(
            [
                {"unit_id": "brutus.u0004", "target_text": "Never written", "flags": ["translated"]},
            ]
        )
    assert admin.unit_get("brutus.u0004")["target_text"] == ""

    with pytest.raises(ValidationError, match="did you mean 'usage_notes'"):
        tr.term_put_batch([{"source_term": "senatus", "notes": "Roman Senate"}])

    # Explicit None for optional fields in unit_put_batch preserves existing text instead of writing 'None'
    tr.unit_put_batch([{"unit_id": "brutus.u0001", "notes": None, "status": None}])
    assert admin.unit_get("brutus.u0001")["notes"] == "Checked"

    # search_units pagination, compact, return_fields, max_text_chars, and max_chars budget
    long_gw_root = tmp_path / "large_scope"
    long_gw = WorkbenchGateway(None, role="admin")
    long_gw.project_init(str(long_gw_root), source_lang="en", target_lang="fr")
    long_gw.unit_import(
        {
            "scope": {"slug": "big", "title": "Big Chapter", "seq": 1},
            "units": [
                {
                    "seq": i,
                    "source_text": f"orator passage {i}: " + ("word " * 80),
                    "target_text": f"discours {i}: " + ("mot " * 80),
                    "status": "translated",
                }
                for i in range(1, 7)
            ],
        }
    )

    s_page1 = long_gw.search_units(
        "orator",
        fields=["source"],
        return_fields=["id", "seq", "source_text"],
        compact=True,
        paginated=True,
        max_text_chars=24,
        limit=2,
        offset=0,
    )
    assert s_page1["total_matching"] == 6
    assert s_page1["returned"] == 2
    assert s_page1["has_more"] is True
    assert s_page1["next_offset"] == 2
    assert s_page1["items"][0]["id"] == "big.u0001"
    assert s_page1["items"][0]["source_text"].endswith("...")
    assert len(s_page1["items"][0]["source_text"]) == 24
    assert "target_text" not in s_page1["items"][0]

    s_page2 = long_gw.search_units(
        "orator",
        fields=["source"],
        return_fields=["id", "seq"],
        compact=True,
        paginated=True,
        limit=4,
        offset=s_page1["next_offset"],
    )
    assert s_page2["returned"] == 4
    assert s_page2["has_more"] is False
    assert "next_offset" not in s_page2
    assert [x["id"] for x in s_page2["items"]] == [
        "big.u0003",
        "big.u0004",
        "big.u0005",
        "big.u0006",
    ]

    # Budget-capped unit_list stops before exceeding max_chars and sets next_offset + truncated_by_budget
    budget_page1 = long_gw.unit_list(
        scope="big", compact=True, paginated=True, limit=100, offset=0, max_chars=2200
    )
    assert 1 <= budget_page1["returned"] < 6
    assert budget_page1["total_matching"] == 6
    assert budget_page1["has_more"] is True
    assert budget_page1["truncated_by_budget"] is True
    assert budget_page1["next_offset"] == budget_page1["returned"]

    budget_page2 = long_gw.unit_list(
        scope="big",
        compact=True,
        paginated=True,
        limit=100,
        offset=budget_page1["next_offset"],
        max_chars=2200,
    )
    assert budget_page2["items"][0]["seq"] == budget_page1["returned"] + 1

    # Even if a single unit alone exceeds max_chars, at least 1 unit is returned so pagination never stalls
    single_oversized = long_gw.unit_list(
        scope="big", compact=True, paginated=True, limit=10, offset=0, max_chars=50
    )
    assert single_oversized["returned"] == 1
    assert single_oversized["has_more"] is True
    assert single_oversized["next_offset"] == 1
    assert single_oversized["truncated_by_budget"] is True


def test_dynamic_project_init_open_ingest_text_and_root_guardrail(tmp_path: Path) -> None:
    from sarcinator.errors import ProjectNotFoundError, ValidationError

    gw = WorkbenchGateway(None, role="admin", agent_id="mcp-admin")
    unbound_info = gw.project_info()
    assert unbound_info["project"] is None
    assert "project.open" in unbound_info["role"]["allowed_tools"]
    assert "project.init" in unbound_info["role"]["allowed_tools"]
    assert "ingest.text" in unbound_info["role"]["allowed_tools"]

    with pytest.raises(ProjectNotFoundError):
        gw.unit_list()

    proj_a = tmp_path / "book_a"
    init_res = gw.project_init(str(proj_a), source_lang="la", target_lang="en", project_name="Book A")
    assert init_res["active"] is True
    assert init_res["project"]["name"] == "Book A"

    src_a = proj_a / "source.txt"
    src_a.write_text("[1] Alpha prima.\n\n[2] Secunda.\n", encoding="utf-8")
    ing = gw.ingest_text("source.txt", "ch01", unit_pattern=r"^\[(?P<section>\d+)\]")
    assert ing["units_inserted"] == 2
    gw.unit_put("ch01.u0001", target_text="First alpha.", set_flags=["translated"])

    # Create a second project and switch with project_open
    proj_b = tmp_path / "book_b"
    init_project(proj_b, source_lang="ja", target_lang="en", project_name="Book B")
    switched = gw.project_open(str(proj_b))
    assert switched["project"]["name"] == "Book B"
    assert switched["counts"]["units"] == 0

    # Writing with project_root pointing to Book A must fail while Book B is active
    with pytest.raises(ValidationError, match="Active project root mismatch"):
        gw.summary_put(content="Wrong book", project_root=str(proj_a))
    assert gw.summary_list() == []

    # Switching back works cleanly and passes matching project_root
    gw.project_open(str(proj_a))
    gw.unit_put("ch01.u0002", target_text="Second.", project_root=str(proj_a))
    assert gw.unit_get("ch01.u0002")["target_text"] == "Second."
    gw.ctx.close()


def test_editing_and_analysis_workflows_with_structured_analysis(tmp_path: Path) -> None:
    edit_root = tmp_path / "editing_proj"
    gw_edit = WorkbenchGateway(None, role="admin")
    edit_info = gw_edit.project_init(
        str(edit_root),
        source_lang="en",
        target_lang="en",
        project_name="Novel Edit",
        workflow="editing",
    )
    assert edit_info["project"]["workflow"] == "editing"
    gw_edit.unit_import(
        {
            "scope": {"slug": "ch01", "title": "Chapter 1"},
            "units": [
                {"seq": 1, "source_text": "Original draft sentence."},
                {"seq": 2, "source_text": "Second unedited sentence."},
            ],
        }
    )
    assert gw_edit.unit_get("ch01.u0001")["status"] == "unedited"
    gw_edit.unit_put(
        "ch01.u0001",
        target_text="Polished opening sentence.",
        status="edited",
        set_flags=["edited"],
    )
    resume_edit = gw_edit.session_resume(compact=True)
    assert resume_edit["project"]["workflow"] == "editing"
    assert resume_edit["next_unit"]["id"] == "ch01.u0002"
    assert (edit_root / "exports" / "parallel" / "ch01.md").is_file()
    parallel_md = (edit_root / "exports" / "parallel" / "ch01.md").read_text(encoding="utf-8")
    assert "**Edited:**" in parallel_md
    target_edit_md = (edit_root / "exports" / "target" / "ch01.md").read_text(encoding="utf-8")
    assert "_[Unedited: ch01.u0002]_" in target_edit_md
    gw_edit.ctx.close()

    # Analysis workflow with ordered structured analysis facets, FTS search, batch, revert, and lookahead redaction
    ana_root = tmp_path / "wittgenstein"
    gw = WorkbenchGateway(None, role="admin")
    ana_info = gw.project_init(
        str(ana_root),
        source_lang="en",
        target_lang="en",
        project_name="Philosophical Investigations",
        workflow="analysis",
        analysis_fields=["argument", "key_terms", "cross_refs"],
    )
    assert ana_info["project"]["workflow"] == "analysis"
    assert ana_info["project"]["analysis_fields"] == ["argument", "key_terms", "cross_refs"]
    assert ana_info["project"]["export"]["include_analysis_in_target"] is True

    gw.unit_import(
        {
            "scope": {"slug": "pi_001", "title": "Sections 1-2"},
            "units": [
                {"seq": 1, "source_text": "Augustine describes a particular picture of human language."},
                {"seq": 2, "source_text": "That philosophical concept of meaning fits a primitive language."},
            ],
        }
    )
    assert gw.unit_get("pi_001.u0001")["status"] == "unannotated"

    gw.unit_put(
        "pi_001.u0001",
        analysis={
            "cross_refs": ["PI §2", "PI §43"],
            "argument": "Critique of ostensive naming as the sole basis of meaning",
            "key_terms": ["language-game", "ostensive definition"],
            "extra_note": "Compare Tractatus 3.203",
        },
        status="annotated",
        set_flags=["annotated"],
    )
    # Merge updates + remove a facet via None
    gw.unit_put(
        "pi_001.u0001",
        analysis={"extra_note": None, "argument": "Critique of the Augustinian picture"},
        merge_analysis=True,
    )
    u1 = gw.unit_get("pi_001.u0001")
    assert "extra_note" not in u1["analysis"]
    assert u1["analysis"]["cross_refs"] == ["PI §2", "PI §43"]

    # Search inside structured analysis fields
    hits = gw.search_units("Augustinian", fields=["analysis"], compact=True, paginated=True)
    assert hits["total_matching"] == 1
    assert hits["items"][0]["id"] == "pi_001.u0001"
    assert "Augustinian" in hits["items"][0]["analysis"]["argument"]

    # Batch analysis update & revision revert
    gw.unit_put_batch(
        [
            {
                "unit_id": "pi_001.u0002",
                "analysis": {"argument": "Builder's language-game (§2)"},
                "set_flags": ["annotated"],
                "status": "annotated",
            }
        ]
    )
    hist = gw.unit_history("pi_001.u0001")
    ana_revs = [r for r in hist if r["field"] == "analysis_json"]
    assert len(ana_revs) >= 2
    gw.unit_revert("pi_001.u0001", ana_revs[0]["id"], mode="undo")
    assert "extra_note" in gw.unit_get("pi_001.u0001")["analysis"]

    # Commentary and target exports include ordered analysis facets without [Unannotated] placeholder
    comm_md = (ana_root / "exports" / "commentary" / "pi_001.md").read_text(encoding="utf-8")
    assert "**Commentary:**" in comm_md
    assert "**Analysis:**" in comm_md
    assert comm_md.index("- **argument:**") < comm_md.index("- **key_terms:**") < comm_md.index("- **cross_refs:**")
    target_md = (ana_root / "exports" / "target" / "pi_001.md").read_text(encoding="utf-8")
    assert "_[Unannotated: pi_001.u0001]_" not in target_md
    assert "> - **argument:**" in target_md

    # JSON export includes analysis and project metadata
    scope_json = json.loads((ana_root / "exports" / "json" / "scopes" / "pi_001.json").read_text(encoding="utf-8"))
    assert scope_json["units"][0]["analysis"]["cross_refs"] == ["PI §2", "PI §43"]

    # Lookahead role hides analysis and analysis_json revisions
    la = WorkbenchGateway(gw.ctx, role="lookahead")
    assert la.unit_get("pi_001.u0001")["analysis"] == {}
    assert la.search_units("Tractatus", fields=["analysis"]) == []
    la_revs = la.unit_recent_revisions()
    assert all(
        r["old_value"] is None and r["new_value"] is None
        for r in la_revs
        if r["field"] == "analysis_json"
    )

    # Compatibility: translation statuses still work seamlessly alongside editing/analysis statuses
    gw.unit_put("pi_001.u0002", status="translated")
    assert gw.unit_get("pi_001.u0002")["status"] == "translated"
    gw.ctx.close()



