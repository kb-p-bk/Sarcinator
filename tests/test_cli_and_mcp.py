"""Tests for the Sarcinator CLI and role-scoped MCP server."""

from __future__ import annotations

import json
from pathlib import Path

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from sarcinator.adapters.cli import main as cli_main
from sarcinator.adapters.mcp_server import create_mcp_server
from sarcinator.config import ProjectContext, init_project


def test_cli_end_to_end_workflow(tmp_path: Path, capsys: object) -> None:
    proj_dir = tmp_path / "novel"
    assert (
        cli_main(
            [
                "--json",
                "init",
                str(proj_dir),
                "--source-lang",
                "ja",
                "--target-lang",
                "en",
                "--flag",
                "system_msg:LitRPG box",
            ]
        )
        == 0
    )
    capsys.readouterr()  # type: ignore[attr-defined]

    src_txt = tmp_path / "ch1.txt"
    src_txt.write_text("魔法学院に到着した。\n\n「ここが噂の学院か」", encoding="utf-8")

    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--json",
                "ingest-text",
                str(src_txt),
                "--scope",
                "ch01",
                "--title",
                "Arrival",
            ]
        )
        == 0
    )
    imp_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert imp_out["units_inserted"] == 2

    # Next untranslated unit
    assert cli_main(["--project", str(proj_dir), "--json", "unit", "next", "--without-flag", "translated"]) == 0
    nxt = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert nxt["id"] == "ch01.u0001"

    # Translate + flag
    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--role",
                "translator",
                "--json",
                "unit",
                "put",
                "ch01.u0001",
                "--target",
                "We arrived at the Magic Academy.",
                "--flag",
                "translated",
                "--flag",
                "needs_revisit",
            ]
        )
        == 0
    )
    capsys.readouterr()  # type: ignore[attr-defined]

    # Term put + scan
    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--json",
                "term",
                "put",
                "魔法学院",
                "--target",
                "Magic Academy",
            ]
        )
        == 0
    )
    capsys.readouterr()  # type: ignore[attr-defined]

    assert cli_main(["--project", str(proj_dir), "--json", "term", "scan", "--unit", "ch01.u0001"]) == 0
    scan_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert scan_out["terms"][0]["term"]["target_term"] == "Magic Academy"

    # CLI resume, unit list --order-by updated_at_desc, and unit recent-revisions
    assert cli_main(["--project", str(proj_dir), "--json", "resume", "--scope", "ch01"]) == 0
    resume_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert resume_out["next_unit"]["id"] == "ch01.u0002"
    assert resume_out["recent_units"][0]["id"] == "ch01.u0001"

    assert cli_main(
        ["--project", str(proj_dir), "--json", "unit", "list", "--order-by", "updated_at_desc", "--limit", "1"]
    ) == 0
    ordered_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert [u["id"] for u in ordered_out] == ["ch01.u0001"]

    assert cli_main(["--project", str(proj_dir), "--json", "unit", "recent-revisions", "--limit", "5"]) == 0
    revs_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert len(revs_out) >= 1

    # Lookahead role rejected when attempting unit put
    rc = cli_main(
        [
            "--project",
            str(proj_dir),
            "--role",
            "lookahead",
            "--json",
            "unit",
            "put",
            "ch01.u0002",
            "--target",
            "Forbidden",
        ]
    )
    assert rc == 1
    err_out = json.loads(capsys.readouterr().err)  # type: ignore[attr-defined]
    assert err_out["error"] == "PermissionDeniedError"


def test_mcp_server_role_filtered_tools_and_execution(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")

    async def _run_checks() -> None:
        admin_srv = create_mcp_server(ctx, role="admin")
        admin_tools = {t.name for t in await admin_srv.list_tools()}
        assert {"unit_import", "unit_put", "term_lock", "summary_put", "term_scan"}.issubset(admin_tools)

        # project_info allowed_tools must match the tools actually exposed by MCP
        info_res = await admin_srv.call_tool("project_info", {})
        info_data = json.loads(info_res.content[0].text)
        expected_mcp_names = {name.replace(".", "_") for name in info_data["role"]["allowed_tools"]}
        assert expected_mcp_names == admin_tools

        # Bundled SKILL.md resources are exposed over MCP for any workspace
        resources = await admin_srv.list_resources()
        resource_uris = {str(r.uri) for r in resources}
        assert {"sarcinator://skill", "sarcinator://skill/cli-and-tools"}.issubset(resource_uris)
        assert "sarcinator://skill" in (admin_srv.instructions or "")
        skill_blocks = list(await admin_srv.read_resource("sarcinator://skill"))
        assert "# Sarcinator Translation Workbench" in skill_blocks[0].content
        ref_blocks = list(await admin_srv.read_resource("sarcinator://skill/cli-and-tools"))
        assert "# Sarcinator Tool & CLI Reference" in ref_blocks[0].content

        # Import via admin MCP tool
        imp_res = await admin_srv.call_tool(
            "unit_import",
            {
                "bundle": {
                    "scope": {"slug": "ch01", "title": "Ch 1"},
                    "units": [
                        {"source_text": "勇者の剣。", "target_text": "The Hero's Sword."},
                        {"source_text": "旅が始まる。"},
                    ],
                }
            },
        )
        assert not imp_res.is_error

        # Lookahead MCP server must NOT expose unit_put, term_put, or unit_import
        la_srv = create_mcp_server(ctx, role="lookahead")
        la_tools = {t.name for t in await la_srv.list_tools()}
        assert {"unit_get", "unit_window", "summary_put", "entity_put", "search_units"}.issubset(la_tools)
        assert "unit_put" not in la_tools
        assert "term_put" not in la_tools
        assert "unit_import" not in la_tools

        # unit_get via lookahead hides target_text
        u1_res = await la_srv.call_tool("unit_get", {"unit_id": "ch01.u0001"})
        assert not u1_res.is_error
        u1_data = json.loads(u1_res.content[0].text)
        assert u1_data["source_text"] == "勇者の剣。"
        assert u1_data["target_text"] == ""

        # summary_put via lookahead succeeds and auto-exports summaries.md
        sum_res = await la_srv.call_tool(
            "summary_put",
            {"kind": "lookahead", "title": "Ch1", "content": "Hero sets out."},
        )
        assert not sum_res.is_error
        assert (tmp_path / "exports" / "summaries.md").is_file()

        # Paginated unit_list / term_list and compact unit_put_batch via MCP
        empty_list_res = await admin_srv.call_tool("unit_list", {"scope": "ch01", "flag": "nonexistent", "compact": True})
        assert not empty_list_res.is_error
        empty_payload = json.loads(empty_list_res.content[0].text)
        assert empty_payload == {
            "items": [],
            "returned": 0,
            "total_matching": 0,
            "limit": 100,
            "offset": 0,
            "has_more": False,
        }

        search_res = await admin_srv.call_tool(
            "search_units",
            {
                "query": "勇者",
                "compact": True,
                "return_fields": ["id", "seq", "source_text"],
                "max_text_chars": 10,
                "limit": 1,
                "offset": 0,
            },
        )
        assert not search_res.is_error
        search_payload = json.loads(search_res.content[0].text)
        assert search_payload["returned"] == 1
        assert search_payload["total_matching"] >= 1
        assert search_payload["items"][0]["id"] == "ch01.u0001"

        await admin_srv.call_tool("term_put", {"source_term": "勇者", "target_term": "Hero"})
        terms_res = await admin_srv.call_tool("term_list", {"compact": True})
        assert not terms_res.is_error
        terms_payload = json.loads(terms_res.content[0].text)
        assert terms_payload["returned"] == 1
        assert terms_payload["has_more"] is False
        assert "created_at" not in terms_payload["items"][0]

        batch_res = await admin_srv.call_tool(
            "unit_put_batch",
            {
                "updates": [
                    {
                        "unit_id": "ch01.u0001",
                        "notes": "Batch note",
                        "set_flags": {"source_typo": {"note": "Check kanji"}},
                    }
                ]
            },
        )
        assert not batch_res.is_error
        batch_payload = json.loads(batch_res.content[0].text)
        assert batch_payload["updated"] == 1
        assert batch_payload["units"][0]["flags"] == [{"source_typo": "Check kanji"}]

        tbatch_res = await admin_srv.call_tool(
            "term_put_batch",
            {
                "terms": [
                    {"source_term": "魔王", "target_term": "Demon Lord"},
                    {"source_term": "聖剣", "target_term": "Holy Sword", "locked": True},
                ]
            },
        )
        assert not tbatch_res.is_error
        tbatch_payload = json.loads(tbatch_res.content[0].text)
        assert tbatch_payload["updated"] == 2
        assert tbatch_payload["terms"][1]["locked"] is True

        scan_compact_res = await admin_srv.call_tool(
            "term_scan", {"text": "勇者と魔王", "compact": True}
        )
        assert not scan_compact_res.is_error
        assert "\n" not in scan_compact_res.content[0].text
        scan_compact_payload = json.loads(scan_compact_res.content[0].text)
        assert "aliases" not in scan_compact_payload["terms"][0]

        win_proj_res = await admin_srv.call_tool(
            "unit_window",
            {
                "unit_id": "ch01.u0001",
                "before": 0,
                "after": 1,
                "compact": True,
                "fields": ["id", "flags"],
            },
        )
        assert not win_proj_res.is_error
        assert "\n" not in win_proj_res.content[0].text
        win_proj_payload = json.loads(win_proj_res.content[0].text)
        assert list(win_proj_payload["center"].keys()) == ["id", "flags"]

        # Empty batch calls fail schema/validation check
        with pytest.raises(ToolError):
            await admin_srv.call_tool("unit_put_batch", {"updates": []})
        with pytest.raises(ToolError):
            await admin_srv.call_tool("term_put_batch", {"terms": []})

        # Unknown batch item keys (e.g. 'flags' instead of 'set_flags') are rejected by MCP schema/tool
        tool_defs = {t.name: t for t in await admin_srv.list_tools()}
        unit_batch_item_schema = next(iter(tool_defs["unit_put_batch"].input_schema["$defs"].values()))
        assert unit_batch_item_schema["additionalProperties"] is False
        assert "set_flags" in unit_batch_item_schema["properties"]

        with pytest.raises(ToolError):
            await admin_srv.call_tool(
                "unit_put_batch",
                {"updates": [{"unit_id": "ch01.u0001", "flags": ["translated"]}]},
            )
        with pytest.raises(ToolError):
            await admin_srv.call_tool(
                "term_put_batch",
                {"terms": [{"source_term": "勇者", "notes": "Wrong key"}]},
            )

        # Translator MCP server hides term_lock & unit_revert, and blocks writing to locked unit
        ed_srv = create_mcp_server(ctx, role="editor")
        await ed_srv.call_tool(
            "unit_put",
            {"unit_id": "ch01.u0001", "status": "locked", "set_flags": ["locked"]},
        )

        tr_srv = create_mcp_server(ctx, role="translator")
        tr_tools = {t.name for t in await tr_srv.list_tools()}
        assert "unit_put" in tr_tools
        assert "term_lock" not in tr_tools
        assert "unit_revert" not in tr_tools

        with pytest.raises(ToolError, match="PermissionDeniedError"):
            await tr_srv.call_tool(
                "unit_put",
                {"unit_id": "ch01.u0001", "target_text": "Overwrite attempt"},
            )

    anyio.run(_run_checks)

    # Also verify CLI entrypoint can reopen the project cleanly
    reopened = ProjectContext.open(tmp_path)
    assert reopened.config.source_lang == "ja"


def test_cli_batch_compact_paginated_and_resume(tmp_path: Path, capsys: object) -> None:
    proj_dir = tmp_path / "latin"
    assert cli_main(["init", str(proj_dir), "--source-lang", "la", "--target-lang", "en"]) == 0
    ctx = ProjectContext.open(proj_dir)
    from sarcinator.gateway import WorkbenchGateway

    admin = WorkbenchGateway(ctx, role="admin")
    admin.unit_import(
        {
            "scope": {"slug": "brutus", "title": "Brutus"},
            "units": [
                {"source_text": "[1] First."},
                {"source_text": "[2] Second."},
            ],
        }
    )
    admin.term_put(source_term="consul", target_term="consul")
    capsys.readouterr()  # type: ignore[attr-defined]

    batch_file = tmp_path / "batch.json"
    batch_file.write_text(
        json.dumps(
            [
                {
                    "unit_id": "brutus.u0001",
                    "target_text": "[1] First EN.",
                    "set_flags": {"translated": True, "source_typo": {"note": "typo note"}},
                }
            ]
        ),
        encoding="utf-8",
    )
    assert cli_main(["--project", str(proj_dir), "--json", "unit", "put-batch", "--file", str(batch_file)]) == 0
    batch_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert batch_out["updated"] == 1
    assert batch_out["units"][0]["flags"] == [{"source_typo": "typo note"}, "translated"]

    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--json",
                "unit",
                "list",
                "--scope",
                "brutus",
                "--compact",
                "--paginated",
                "--limit",
                "1",
            ]
        )
        == 0
    )
    list_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert list_out["returned"] == 1
    assert list_out["total_matching"] == 2
    assert list_out["has_more"] is True
    assert "created_at" not in list_out["items"][0]

    assert cli_main(["--project", str(proj_dir), "--json", "term", "list", "--compact", "--paginated"]) == 0
    term_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert term_out["returned"] == 1
    assert "created_at" not in term_out["items"][0]

    term_batch_file = tmp_path / "term_batch.json"
    term_batch_file.write_text(
        json.dumps(
            [
                {"source_term": "praetor", "target_term": "praetor", "aliases": ["praetor*"]},
                {"source_term": "tribunus", "target_term": "tribune"},
            ]
        ),
        encoding="utf-8",
    )
    assert cli_main(["--project", str(proj_dir), "--json", "term", "put-batch", "--file", str(term_batch_file)]) == 0
    tbatch_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert tbatch_out["updated"] == 2
    assert "created_at" not in tbatch_out["terms"][0]

    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--json",
                "resume",
                "--scope",
                "brutus",
                "--compact",
                "--no-recent",
                "--no-next-window",
            ]
        )
        == 0
    )
    resume_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert resume_out["recent_units"] == []
    assert resume_out["next_window"] is None
    assert [u["id"] for u in resume_out["flagged_units"]] == ["brutus.u0001"]
    assert "source_text" not in resume_out["flagged_units"][0]
    assert "target_text" not in resume_out["flagged_units"][0]

    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--json",
                "resume",
                "--scope",
                "brutus",
                "--compact",
                "--no-flagged",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["flagged_units"] == []  # type: ignore[attr-defined]

    assert (
        cli_main(
            ["--project", str(proj_dir), "--json", "term", "scan", "--text", "praetorem", "--compact"]
        )
        == 0
    )
    scan_cli = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert scan_cli["terms"][0]["source_term"] == "praetor"
    assert "aliases" not in scan_cli["terms"][0]

    assert (
        cli_main(
            [
                "--project",
                str(proj_dir),
                "--json",
                "unit",
                "window",
                "brutus.u0001",
                "--compact",
                "--field",
                "id,flags",
            ]
        )
        == 0
    )
    win_raw = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "\n" not in win_raw.strip()
    win_cli = json.loads(win_raw)
    assert list(win_cli["center"].keys()) == ["id", "flags"]


def test_bundled_skill_matches_workspace_skill() -> None:
    from sarcinator.skill import read_cli_and_tools_markdown, read_skill_markdown

    repo_root = Path(__file__).resolve().parent.parent
    ws_skill = (repo_root / ".agents" / "skills" / "sarcinator" / "SKILL.md").read_text(encoding="utf-8")
    ws_ref = (repo_root / ".agents" / "skills" / "sarcinator" / "references" / "cli_and_tools.md").read_text(
        encoding="utf-8"
    )
    assert read_skill_markdown() == ws_skill
    assert read_cli_and_tools_markdown() == ws_ref


def test_mcp_unbound_init_open_ingest_root_guard_and_roots_autodetect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from mcp.types import ClientCapabilities, RootsCapability

    async def _run() -> None:
        srv = create_mcp_server(None, role="admin")
        info0 = json.loads((await srv.call_tool("project_info", {})).content[0].text)
        assert info0["project"] is None

        with pytest.raises(ToolError, match="ProjectNotFoundError"):
            await srv.call_tool("unit_list", {})

        book1 = tmp_path / "book1"
        init_res = await srv.call_tool(
            "project_init",
            {
                "path": str(book1),
                "source_lang": "la",
                "target_lang": "en",
                "target_unit_label_attr": "section",
            },
        )
        assert not init_res.is_error
        init_data = json.loads(init_res.content[0].text)
        assert init_data["active"] is True

        (book1 / "raw.txt").write_text("[1] Primo.\n\n[2] Secundo.\n", encoding="utf-8")
        ing_res = await srv.call_tool(
            "ingest_text",
            {
                "file_path": "raw.txt",
                "scope": "main",
                "unit_pattern": r"^\[(?P<section>\d+)\]",
                "project_root": str(book1.resolve()),
            },
        )
        assert not ing_res.is_error
        assert json.loads(ing_res.content[0].text)["units_inserted"] == 2

        book2 = tmp_path / "book2"
        init_project(book2, source_lang="ja", target_lang="en", project_name="Book Two")
        open_res = await srv.call_tool("project_open", {"path": str(book2)})
        assert json.loads(open_res.content[0].text)["project"]["name"] == "Book Two"

        # Mismatched project_root blocks accidental cross-book write
        with pytest.raises(ToolError, match="Active project root mismatch"):
            await srv.call_tool(
                "unit_put_batch",
                {
                    "updates": [{"unit_id": "main.u0001", "target_text": "Oops"}],
                    "project_root": str(book1.resolve()),
                },
            )

        # Unbound MCP server auto-detects workspace root via MCP roots/list and roots/list_changed
        from mcp.types import NotificationParams

        roots_srv = create_mcp_server(None, role="admin")
        active_roots = [book1]

        class _FakeSession:
            client_capabilities = ClientCapabilities(roots=RootsCapability(listChanged=True))

            async def list_roots(self) -> SimpleNamespace:
                return SimpleNamespace(
                    roots=[SimpleNamespace(uri=p.resolve().as_uri(), name=p.name) for p in active_roots]
                )

        fake_ctx = SimpleNamespace(session=_FakeSession())
        info_wrapper = roots_srv._tool_manager.get_tool("project_info").fn
        auto_info1 = await info_wrapper(sarcinator_mcp_ctx=fake_ctx)
        assert Path(auto_info1["project"]["root"]) == book1.resolve()

        # Firing notifications/roots/list_changed and switching workspace root re-binds cleanly
        active_roots = [book2]
        notif_entry = roots_srv._lowlevel_server.get_notification_handler("notifications/roots/list_changed")
        assert notif_entry is not None
        await notif_entry.handler(NotificationParams())

        auto_info2 = await info_wrapper(sarcinator_mcp_ctx=fake_ctx)
        assert Path(auto_info2["project"]["root"]) == book2.resolve()
        assert auto_info2["project"]["name"] == "Book Two"

        # Switching to an uninitialized directory unbinds the stale Book Two context
        uninit_dir = tmp_path / "fresh_folder"
        uninit_dir.mkdir()
        active_roots = [uninit_dir]
        await notif_entry.handler(NotificationParams())

        unbound_info = await info_wrapper(sarcinator_mcp_ctx=fake_ctx)
        assert unbound_info["project"] is None
        assert unbound_info["status"] == "unbound"
        assert unbound_info["client_roots"] == [str(uninit_dir.resolve())]

    anyio.run(_run)

    # CLI 'mcp' without --project passes pinned=False even if cwd contains a sarcinator.toml
    empty_dir = tmp_path / "empty_cwd"
    empty_dir.mkdir()
    captured: list[tuple[object, bool | None]] = []

    import sarcinator.adapters.mcp_server as mcp_mod

    monkeypatch.setattr(
        mcp_mod,
        "run_mcp_server",
        lambda ctx, **kw: captured.append((ctx, kw.get("pinned"))),
    )
    monkeypatch.chdir(empty_dir)
    assert cli_main(["mcp"]) == 0
    assert captured == [(None, False)]

    monkeypatch.chdir(tmp_path / "book1")
    assert cli_main(["mcp"]) == 0
    assert captured[-1][0] is not None
    assert captured[-1][1] is False

    assert cli_main(["--project", str(tmp_path / "book1"), "mcp"]) == 0
    assert captured[-1][1] is True

