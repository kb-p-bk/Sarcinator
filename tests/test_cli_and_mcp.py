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
