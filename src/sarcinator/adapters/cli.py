"""Command-line interface (`sarcinator`) backed by WorkbenchGateway."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from sarcinator.config import ProjectContext, init_project
from sarcinator.errors import ProjectNotFoundError, SarcinatorError
from sarcinator.gateway import WorkbenchGateway
from sarcinator.models import AttrDefinition, FlagDefinition
from sarcinator.services.units import _UNSET


def _parse_scalar(raw: str) -> Any:
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    if (raw.startswith("{") and raw.endswith("}")) or (
        raw.startswith("[") and raw.endswith("]")
    ):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
    return raw


def _parse_kv(items: list[str] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"Expected key=value, got {item!r}")
        k, v = item.split("=", 1)
        result[k.strip()] = _parse_scalar(v.strip())
    return result


def _parse_flag_spec(items: list[str] | None) -> dict[str, Any] | None:
    if not items:
        return None
    flags: dict[str, Any] = {}
    for item in items:
        if "=" in item:
            k, v = item.split("=", 1)
            flags[k.strip()] = _parse_scalar(v.strip())
        else:
            flags[item.strip()] = True
    return flags


def _parse_init_flag(raw: str) -> FlagDefinition:
    parts = raw.split(":", 1)
    return FlagDefinition(
        name=parts[0].strip(),
        description=parts[1].strip() if len(parts) > 1 else "",
        category="custom",
    )


def _parse_init_attr(raw: str) -> AttrDefinition:
    parts = raw.split(":", 2)
    name = parts[0].strip()
    vtype = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "string"
    default = _parse_scalar(parts[2].strip()) if len(parts) > 2 else None
    return AttrDefinition(name=name, value_type=vtype, default=default)


def _open_gateway(args: argparse.Namespace) -> WorkbenchGateway:
    ctx = ProjectContext.open(args.project)
    role = args.role or os.environ.get("SARCINATOR_ROLE", "admin")
    agent = args.agent or os.environ.get("SARCINATOR_AGENT", "cli")
    return WorkbenchGateway(ctx, role=role, agent_id=agent)


def _emit(data: Any, *, as_json: bool, minify: bool = False) -> None:
    if as_json:
        if minify:
            print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if isinstance(data, str):
        print(data)
    elif minify:
        print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sarcinator",
        description="Sarcinator — composable translation workbench CLI",
    )
    parser.add_argument("--project", default=None, help="Path inside a Sarcinator workspace")
    parser.add_argument("--role", default=None, help="Role name (defaults to $SARCINATOR_ROLE or admin)")
    parser.add_argument("--agent", default=None, help="Agent identifier for audit revisions")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON output")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a Sarcinator project")
    p_init.add_argument("dir", nargs="?", default=".", help="Target project directory")
    p_init.add_argument("--source-lang", required=True, help="Source language code (e.g. ja, zh, ko)")
    p_init.add_argument("--target-lang", required=True, help="Target language code (e.g. en)")
    p_init.add_argument("--name", default="", help="Project display name")
    p_init.add_argument("--workflow", choices=["translation", "editing", "analysis"], default="translation", help="Project workflow preset (adapts default statuses, flags, placeholders, and parallel export dir)")
    p_init.add_argument("--analysis-field", action="append", help="Recommended ordered structured analysis facet name (repeatable)")
    p_init.add_argument("--export-mode", choices=["on_write", "manual"], default="on_write")
    p_init.add_argument("--include-notes-in-target", action="store_true", help="Render unit notes in target Markdown exports")
    p_init.add_argument("--include-flag-notes-in-target", action="store_true", help="Render non-empty unit flag notes in target Markdown exports")
    p_init.add_argument("--include-flag-notes-in-bilingual", action="store_true", help="Render non-empty unit flag notes in bilingual/parallel Markdown exports")
    p_init.add_argument("--include-analysis-in-target", action="store_true", default=None, help="Render structured unit.analysis facets in target Markdown exports (defaults to true for workflow=analysis)")
    p_init.add_argument("--parallel-dir", default="", help="Override parallel/bilingual export subdirectory name (defaults to bilingual, parallel, or commentary by workflow)")
    p_init.add_argument("--target-label-attr", default="", help="Optional unit attribute name rendered as heading in target exports")
    p_init.add_argument("--target-summary-kind", action="append", help="Summary kind exported as a companion Markdown file in exports/target/ (repeatable)")
    p_init.add_argument("--inline-target-summary-kind", action="append", help="Summary kind embedded at the top of exports/target/<scope>.md (repeatable)")
    p_init.add_argument("--target-summary-links", action="store_true", help="Prepend navigation links to companion summary files in exports/target/<scope>.md")
    p_init.add_argument("--target-section-heading-kind", action="append", help="Summary kind whose start_unit_id injects section headings above matching units in exports/target/<scope>.md (repeatable)")
    p_init.add_argument("--target-section-breaks", action="store_true", help="Emit --- horizontal breaks above anchored section headings in exports/target/<scope>.md")
    p_init.add_argument("--target-heading-attr", default="", help="Unit attribute name rendered as ## heading whenever its non-empty value changes in target exports")
    p_init.add_argument("--target-break-flag", default="", help="Unit flag name that emits a --- break above the unit in target exports")
    p_init.add_argument("--target-toc", action="store_true", help="Prepend a Table of Contents with nested anchor links in exports/target/<scope>.md")
    p_init.add_argument("--target-toc-collapsible", action="store_true", help="Wrap the target Table of Contents in a collapsible <details> block")
    p_init.add_argument("--target-toc-title", default="Contents", help="Title for the target Table of Contents heading or <summary> block")
    p_init.add_argument("--target-combined-file", default="", help="Optional combined Markdown filename in exports/target/ concatenating all scopes in order (e.g. 'book.md')")
    p_init.add_argument("--flag", action="append", help="Custom flag spec 'name[:description]'")
    p_init.add_argument("--attr", action="append", help="Custom attr spec 'name[:type[:default]]'")
    p_init.add_argument("--overwrite", action="store_true")

    # info
    sub.add_parser("info", help="Show project metadata, counts, flags, and role permissions")

    # flag
    p_flag = sub.add_parser("flag", help="Manage flag definitions")
    sub_flag = p_flag.add_subparsers(dest="subcommand", required=True)
    p_flag_def = sub_flag.add_parser("define", help="Define a flag")
    p_flag_def.add_argument("name")
    p_flag_def.add_argument("--type", dest="value_type", choices=["bool", "string", "enum"], default="bool")
    p_flag_def.add_argument("--allowed", default="", help="Comma-separated allowed values for enum")
    p_flag_def.add_argument("--category", default="custom")
    p_flag_def.add_argument("--desc", default="")
    sub_flag.add_parser("list", help="List flag definitions")

    # attr
    p_attr = sub.add_parser("attr", help="Manage custom attribute definitions")
    sub_attr = p_attr.add_subparsers(dest="subcommand", required=True)
    p_attr_def = sub_attr.add_parser("define", help="Define an attribute")
    p_attr_def.add_argument("name")
    p_attr_def.add_argument("--target", dest="target_kind", choices=["unit", "scope", "both"], default="unit")
    p_attr_def.add_argument("--type", dest="value_type", choices=["string", "int", "float", "bool", "json"], default="string")
    p_attr_def.add_argument("--default", default=None)
    p_attr_def.add_argument("--desc", default="")
    sub_attr.add_parser("list", help="List attribute definitions")

    # scope
    p_scope = sub.add_parser("scope", help="Manage logical scopes (chapters/arcs/scenes)")
    sub_scope = p_scope.add_subparsers(dest="subcommand", required=True)
    p_sc_up = sub_scope.add_parser("upsert", help="Create or update a scope")
    p_sc_up.add_argument("slug")
    p_sc_up.add_argument("--title", default="")
    p_sc_up.add_argument("--kind", default="chapter")
    p_sc_up.add_argument("--seq", type=int, default=None)
    p_sc_up.add_argument("--parent", default=None)
    p_sc_up.add_argument("--attr", action="append")
    sub_scope.add_parser("list", help="List scopes")

    # import
    p_imp = sub.add_parser("import", help="Import canonical JSON/JSONL bundles")
    src_grp = p_imp.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--file", help="Path to .json or .jsonl file")
    src_grp.add_argument("--stdin", action="store_true", help="Read JSON or JSONL from stdin")
    p_imp.add_argument("--jsonl", action="store_true", help="Parse stdin as JSONL")
    p_imp.add_argument("--on-conflict", choices=["error", "skip", "update", "replace"], default="error")
    p_imp.add_argument("--overwrite-target", action="store_true")
    p_imp.add_argument("--no-auto-define-flags", action="store_true")

    # ingest-text
    p_ing = sub.add_parser("ingest-text", help="Convenience starter helper for .txt/.md files")
    p_ing.add_argument("file", help="Path to .txt or .md file")
    p_ing.add_argument("--scope", required=True, help="Target scope slug")
    p_ing.add_argument("--title", default="")
    p_ing.add_argument("--format", choices=["auto", "txt", "md"], default="auto")
    p_ing.add_argument("--mode", choices=["paragraph", "line", "char_budget", "whole"], default="paragraph")
    p_ing.add_argument("--paragraph-break", choices=["auto", "double", "single"], default="auto")
    p_ing.add_argument("--min-chars", type=int, default=None)
    p_ing.add_argument("--max-chars", type=int, default=None)
    p_ing.add_argument("--split-headings", action="store_true")
    p_ing.add_argument("--heading-level", type=int, default=1)
    p_ing.add_argument("--chapter-pattern", default=None)
    p_ing.add_argument("--unit-pattern", default=None, help="Regex marking unit boundaries (supports named groups as unit attributes)")
    p_ing.add_argument("--flag", action="append")
    p_ing.add_argument("--attr", action="append")
    p_ing.add_argument("--on-conflict", choices=["error", "skip", "update", "replace"], default="error")

    # ingest-batch
    p_ingb = sub.add_parser("ingest-batch", help="Ingest multiple .txt/.md files in a single transaction")
    p_ingb.add_argument("--file", dest="files", action="append", help="File path to ingest (repeatable)")
    p_ingb.add_argument("--glob", dest="glob_pattern", default=None, help="Glob pattern of files to ingest (e.g. 'chapters/*.txt')")
    p_ingb.add_argument("--scope-mode", choices=["per_file", "single_scope"], default="per_file")
    p_ingb.add_argument("--scope", default=None, help="Target scope slug (required for single_scope, optional prefix for per_file)")
    p_ingb.add_argument("--format", choices=["auto", "txt", "md"], default="auto")
    p_ingb.add_argument("--mode", choices=["paragraph", "line", "char_budget", "whole"], default="paragraph")
    p_ingb.add_argument("--paragraph-break", choices=["auto", "double", "single"], default="auto")
    p_ingb.add_argument("--min-chars", type=int, default=None)
    p_ingb.add_argument("--max-chars", type=int, default=None)
    p_ingb.add_argument("--split-headings", action="store_true")
    p_ingb.add_argument("--heading-level", type=int, default=1)
    p_ingb.add_argument("--chapter-pattern", default=None)
    p_ingb.add_argument("--unit-pattern", default=None)
    p_ingb.add_argument("--flag", action="append")
    p_ingb.add_argument("--attr", action="append")
    p_ingb.add_argument("--on-conflict", choices=["error", "skip", "update", "replace"], default="error")

    # unit
    p_unit = sub.add_parser("unit", help="Read, translate, window, flag, and revert units")
    sub_unit = p_unit.add_subparsers(dest="subcommand", required=True)

    p_ug = sub_unit.add_parser("get")
    p_ug.add_argument("unit_id")

    p_uw = sub_unit.add_parser("window")
    p_uw.add_argument("unit_id")
    p_uw.add_argument("--before", type=int, default=5)
    p_uw.add_argument("--after", type=int, default=3)
    p_uw.add_argument("--same-scope", action="store_true")
    p_uw.add_argument("--compact", action="store_true")
    p_uw.add_argument("--field", action="append", help="Project specific unit fields (repeatable or comma-separated)")

    p_un = sub_unit.add_parser("next")
    p_un.add_argument("--scope", default=None)
    p_un.add_argument("--flag", default=None)
    p_un.add_argument("--without-flag", default=None)
    p_un.add_argument("--status", default=None)
    p_un.add_argument("--attr", action="append")

    p_ul = sub_unit.add_parser("list")
    p_ul.add_argument("--scope", default=None)
    p_ul.add_argument("--flag", default=None)
    p_ul.add_argument("--without-flag", default=None)
    p_ul.add_argument("--status", default=None)
    p_ul.add_argument("--attr", action="append")
    p_ul.add_argument("--order-by", choices=["seq", "updated_at_desc", "updated_at_asc"], default="seq")
    p_ul.add_argument("--limit", type=int, default=100)
    p_ul.add_argument("--offset", type=int, default=0)
    p_ul.add_argument("--compact", action="store_true")
    p_ul.add_argument("--paginated", action="store_true")
    p_ul.add_argument("--field", action="append", help="Project specific unit fields (repeatable or comma-separated)")
    p_ul.add_argument("--max-chars", type=int, default=None, help="Cap total serialized JSON response chars (stops cleanly before budget)")
    p_ul.add_argument("--max-text-chars", type=int, default=None, help="Truncate source_text/target_text/notes previews to N chars")

    p_up = sub_unit.add_parser("put")
    p_up.add_argument("unit_id")
    p_up.add_argument("--target", default=None)
    p_up.add_argument("--notes", default=None)
    p_up.add_argument("--analysis", default=None, help="JSON object of structured analysis facets")
    p_up.add_argument("--no-merge-analysis", action="store_true", help="Replace existing unit analysis rather than merging")
    p_up.add_argument("--status", default=None)
    p_up.add_argument("--flag", action="append", help="Set flag 'name' or 'name=value'")
    p_up.add_argument("--clear-flag", action="append")
    p_up.add_argument("--attr", action="append")
    p_up.add_argument("--reason", default="")
    p_up.add_argument("--compact", action="store_true")

    p_upb = sub_unit.add_parser("put-batch")
    upb_grp = p_upb.add_mutually_exclusive_group(required=True)
    upb_grp.add_argument("--file", default=None, help="JSON file containing list of unit updates")
    upb_grp.add_argument("--stdin", action="store_true", help="Read JSON update list from stdin")
    p_upb.add_argument("--full", action="store_true", help="Return full unit payloads instead of compact acks")

    p_uf = sub_unit.add_parser("flag")
    p_uf.add_argument("unit_ids", nargs="+")
    p_uf.add_argument("--set", dest="set_flags", action="append")
    p_uf.add_argument("--clear", dest="clear_flags", action="append")
    p_uf.add_argument("--reason", default="")

    p_ua = sub_unit.add_parser("attr")
    p_ua.add_argument("unit_id")
    p_ua.add_argument("pairs", nargs="+", help="key=value pairs")
    p_ua.add_argument("--replace", action="store_true")

    p_uh = sub_unit.add_parser("history")
    p_uh.add_argument("unit_id")
    p_uh.add_argument("--limit", type=int, default=50)

    p_ur = sub_unit.add_parser("revert")
    p_ur.add_argument("unit_id")
    p_ur.add_argument("revision_id", type=int)
    p_ur.add_argument("--mode", choices=["undo", "restore"], default="undo")

    p_urr = sub_unit.add_parser("recent-revisions")
    p_urr.add_argument("--scope", default=None)
    p_urr.add_argument("--unit", dest="unit_id", default=None)
    p_urr.add_argument("--limit", type=int, default=20)

    # resume
    p_res = sub.add_parser("resume", help="One-call session resume context bundle")
    p_res.add_argument("--scope", default=None)
    p_res.add_argument("--before", type=int, default=3)
    p_res.add_argument("--after", type=int, default=5)
    p_res.add_argument("--recent", type=int, default=5)
    p_res.add_argument("--flagged-limit", type=int, default=10)
    p_res.add_argument("--no-terms", action="store_true")
    p_res.add_argument("--no-recent", action="store_true")
    p_res.add_argument("--no-flagged", action="store_true")
    p_res.add_argument("--no-next-window", action="store_true")
    p_res.add_argument("--compact", action="store_true")

    # summary
    p_sum = sub.add_parser("summary", help="Manage scoped recaps and look-ahead summaries")
    sub_sum = p_sum.add_subparsers(dest="subcommand", required=True)
    p_sp = sub_sum.add_parser("put")
    p_sp.add_argument("--id", dest="summary_id", default=None)
    p_sp.add_argument("--kind", default="recap")
    p_sp.add_argument("--title", default="")
    p_sp.add_argument("--scope", default=None)
    p_sp.add_argument("--start-unit", default=None)
    p_sp.add_argument("--end-unit", default=None)
    p_sp.add_argument("--content", required=True)

    p_sg = sub_sum.add_parser("get")
    p_sg.add_argument("summary_id")

    p_sl = sub_sum.add_parser("list")
    p_sl.add_argument("--scope", default=None)
    p_sl.add_argument("--kind", default=None)
    p_sl.add_argument("--limit", type=int, default=100)

    p_sd = sub_sum.add_parser("delete")
    p_sd.add_argument("summary_id")

    # entity
    p_ent = sub.add_parser("entity", help="Manage characters, locations, and world entities")
    sub_ent = p_ent.add_subparsers(dest="subcommand", required=True)
    p_ep = sub_ent.add_parser("put")
    p_ep.add_argument("canonical_name")
    p_ep.add_argument("--id", dest="entity_id", default=None)
    p_ep.add_argument("--target", default="")
    p_ep.add_argument("--kind", default="character")
    p_ep.add_argument("--alias", action="append")
    p_ep.add_argument("--voice", default="")
    p_ep.add_argument("--trait", action="append")
    p_ep.add_argument("--first-unit", default=None)

    p_eg = sub_ent.add_parser("get")
    p_eg.add_argument("entity_id_or_name")

    p_el = sub_ent.add_parser("list")
    p_el.add_argument("--kind", default=None)
    p_el.add_argument("--limit", type=int, default=200)

    p_esa = sub_ent.add_parser("state-add")
    p_esa.add_argument("entity_id_or_name")
    p_esa.add_argument("--notes", required=True)
    p_esa.add_argument("--scope", default=None)
    p_esa.add_argument("--start-unit", default=None)
    p_esa.add_argument("--end-unit", default=None)
    p_esa.add_argument("--trait", action="append")

    p_esl = sub_ent.add_parser("state-list")
    p_esl.add_argument("entity_id_or_name")

    # term
    p_term = sub.add_parser("term", help="Manage glossary terms and CJK term scanning")
    sub_term = p_term.add_subparsers(dest="subcommand", required=True)
    p_tp = sub_term.add_parser("put")
    p_tp.add_argument("source_term")
    p_tp.add_argument("--id", dest="term_id", default=None)
    p_tp.add_argument("--target", default="")
    p_tp.add_argument("--alias", action="append")
    p_tp.add_argument("--category", default="general")
    p_tp.add_argument("--notes", default="")
    p_tp.add_argument("--case-sensitive", action="store_true")
    p_tp.add_argument("--locked", action="store_true")
    p_tp.add_argument("--scope", default=None)

    p_tpb = sub_term.add_parser("put-batch")
    tpb_src = p_tpb.add_mutually_exclusive_group(required=True)
    tpb_src.add_argument("--file", default=None, help="JSON array of glossary term objects")
    tpb_src.add_argument("--stdin", action="store_true", help="Read JSON array from stdin")
    p_tpb.add_argument("--full", action="store_true", help="Return full term objects instead of compact summaries")

    p_tg = sub_term.add_parser("get")
    p_tg.add_argument("term_id_or_source")
    p_tg.add_argument("--scope", default=None)

    p_tl = sub_term.add_parser("list")
    p_tl.add_argument("--category", default=None)
    p_tl.add_argument("--scope", default=None)
    p_tl.add_argument("--locked", choices=["true", "false"], default=None)
    p_tl.add_argument("--limit", type=int, default=500)
    p_tl.add_argument("--compact", action="store_true")
    p_tl.add_argument("--paginated", action="store_true")

    p_tlk = sub_term.add_parser("lock")
    p_tlk.add_argument("term_id_or_source")
    p_tlk.add_argument("--unlock", action="store_true")
    p_tlk.add_argument("--scope", default=None)

    p_ts = sub_term.add_parser("scan")
    scan_grp = p_ts.add_mutually_exclusive_group(required=True)
    scan_grp.add_argument("--text", default=None)
    scan_grp.add_argument("--unit", dest="unit_id", default=None)
    p_ts.add_argument("--before", type=int, default=0)
    p_ts.add_argument("--after", type=int, default=0)
    p_ts.add_argument("--scope", default=None)
    p_ts.add_argument("--no-entities", action="store_true")
    p_ts.add_argument("--compact", action="store_true")

    # search
    p_srch = sub.add_parser("search", help="Search units, glossary, and summaries")
    sub_srch = p_srch.add_subparsers(dest="subcommand", required=True)

    p_su = sub_srch.add_parser("units")
    p_su.add_argument("query")
    p_su.add_argument("--field", action="append", choices=["source", "target", "notes", "analysis"])
    p_su.add_argument("--scope", default=None)
    p_su.add_argument("--flag", default=None)
    p_su.add_argument("--without-flag", default=None)
    p_su.add_argument("--status", default=None)
    p_su.add_argument("--attr", action="append")
    p_su.add_argument("--limit", type=int, default=25)
    p_su.add_argument("--offset", type=int, default=0)
    p_su.add_argument("--compact", action="store_true")
    p_su.add_argument("--paginated", action="store_true")
    p_su.add_argument("--return-field", action="append", help="Project specific unit fields on search hits (repeatable or comma-separated)")
    p_su.add_argument("--max-chars", type=int, default=None, help="Cap total serialized JSON response chars")
    p_su.add_argument("--max-text-chars", type=int, default=None, help="Truncate source_text/target_text/notes snippets to N chars")

    p_sg2 = sub_srch.add_parser("glossary")
    p_sg2.add_argument("query")
    p_sg2.add_argument("--scope", default=None)
    p_sg2.add_argument("--category", default=None)
    p_sg2.add_argument("--limit", type=int, default=25)

    p_ss2 = sub_srch.add_parser("summaries")
    p_ss2.add_argument("query")
    p_ss2.add_argument("--scope", default=None)
    p_ss2.add_argument("--kind", default=None)
    p_ss2.add_argument("--limit", type=int, default=25)

    p_si = sub_srch.add_parser("index", help="Index embeddings for semantic search")
    p_si.add_argument("--provider", choices=["auto", "litellm", "openai-compat"], default="auto")
    p_si.add_argument("--model", required=True)
    p_si.add_argument("--entity", dest="entity_type", choices=["unit", "summary", "glossary"], default="unit")
    p_si.add_argument("--field", default="source_text")
    p_si.add_argument("--scope", default=None)
    p_si.add_argument("--api-key", default=None)
    p_si.add_argument("--base-url", default=None)

    p_ssem = sub_srch.add_parser("semantic", help="Semantic vector search over indexed embeddings")
    p_ssem.add_argument("query")
    p_ssem.add_argument("--provider", choices=["auto", "litellm", "openai-compat"], default="auto")
    p_ssem.add_argument("--model", required=True)
    p_ssem.add_argument("--entity", dest="entity_type", choices=["unit", "summary", "glossary"], default="unit")
    p_ssem.add_argument("--field", default="source_text")
    p_ssem.add_argument("--api-key", default=None)
    p_ssem.add_argument("--base-url", default=None)
    p_ssem.add_argument("--limit", type=int, default=10)

    # export
    p_exp = sub.add_parser("export", help="Materialize SQLite state to Markdown and JSON")
    p_exp.add_argument("--scope", default=None)
    p_exp.add_argument("--glossary", action="store_true")
    p_exp.add_argument("--memory", action="store_true")
    p_exp.add_argument("--all", dest="all_items", action="store_true")

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run a role-scoped MCP server")
    p_mcp.add_argument("--transport", choices=["stdio", "streamable-http", "sse"], default="stdio")
    p_mcp.add_argument("--host", default="127.0.0.1")
    p_mcp.add_argument("--port", type=int, default=8000)

    # run (optional API-key runner)
    p_run = sub.add_parser("run", help="Run a role-scoped agent loop using an LLM API key")
    task_grp = p_run.add_mutually_exclusive_group(required=True)
    task_grp.add_argument("--task", default=None, help="Task instructions for the agent")
    task_grp.add_argument("--task-file", default=None, help="Path to a text/markdown task prompt")
    p_run.add_argument(
        "--provider",
        choices=["auto", "litellm", "openai", "openai-compat"],
        default="auto",
        help="LLM backend ('auto' uses litellm if installed, else zero-dep openai-compat)",
    )
    p_run.add_argument("--model", required=True, help="Model identifier (e.g. gpt-4.1-mini, anthropic/claude-sonnet-4-5, gemini/gemini-2.5-flash)")
    p_run.add_argument(
        "--api-key",
        default=None,
        help="API key (defaults to SARCINATOR_API_KEY or provider env var)",
    )
    p_run.add_argument("--base-url", default=None, help="Custom API base URL")
    p_run.add_argument("--system", default=None, help="Custom system prompt override")
    p_run.add_argument("--max-steps", type=int, default=25)
    p_run.add_argument("--temperature", type=float, default=0.2)
    p_run.add_argument("--timeout", type=float, default=120.0)

    return parser


def _dispatch(args: argparse.Namespace) -> Any:
    if args.command == "init":
        extra_flags = [_parse_init_flag(f) for f in (args.flag or [])]
        extra_attrs = [_parse_init_attr(a) for a in (args.attr or [])]
        ctx = init_project(
            args.dir,
            source_lang=args.source_lang,
            target_lang=args.target_lang,
            project_name=args.name,
            workflow=args.workflow,
            extra_flags=extra_flags,
            extra_attrs=extra_attrs,
            analysis_fields=args.analysis_field,
            export_mode=args.export_mode,
            include_notes_in_target=args.include_notes_in_target,
            include_flag_notes_in_target=args.include_flag_notes_in_target,
            include_flag_notes_in_bilingual=args.include_flag_notes_in_bilingual,
            include_analysis_in_target=args.include_analysis_in_target,
            parallel_dir=args.parallel_dir,
            target_unit_label_attr=args.target_label_attr,
            target_summary_kinds=args.target_summary_kind,
            inline_target_summary_kinds=args.inline_target_summary_kind,
            target_summary_links=args.target_summary_links,
            target_section_heading_kinds=args.target_section_heading_kind,
            target_section_breaks=args.target_section_breaks,
            target_heading_attr=args.target_heading_attr,
            target_break_flag=args.target_break_flag,
            target_toc=args.target_toc,
            target_toc_collapsible=args.target_toc_collapsible,
            target_toc_title=args.target_toc_title,
            target_combined_file=args.target_combined_file,
            overwrite=args.overwrite,
        )
        return {
            "initialized": str(ctx.root),
            "source_lang": ctx.config.source_lang,
            "target_lang": ctx.config.target_lang,
            "export_mode": ctx.config.export.mode,
        }

    if args.command == "mcp":
        from sarcinator.adapters.mcp_server import run_mcp_server

        if args.project is not None:
            ctx: ProjectContext | None = ProjectContext.open(args.project)
        else:
            try:
                ctx = ProjectContext.open()
            except ProjectNotFoundError:
                ctx = None
        role = args.role or os.environ.get("SARCINATOR_ROLE", "admin")
        agent = args.agent or os.environ.get("SARCINATOR_AGENT", f"mcp:{role}")
        run_mcp_server(
            ctx,
            role=role,
            agent_id=agent,
            transport=args.transport,
            host=args.host,
            port=args.port,
            pinned=(args.project is not None),
        )
        return None

    if args.command == "run":
        from sarcinator.adapters.runner import AgentRunner, create_llm_client
        from sarcinator.gateway import to_plain

        ctx = ProjectContext.open(args.project)
        role = args.role or os.environ.get("SARCINATOR_ROLE", "admin")
        agent = args.agent or os.environ.get("SARCINATOR_AGENT", f"runner:{role}")
        task_text = (
            Path(args.task_file).read_text(encoding="utf-8")
            if args.task_file
            else str(args.task)
        )
        client = create_llm_client(
            args.provider,
            model=args.model,
            api_key=args.api_key,
            base_url=args.base_url,
            temperature=args.temperature,
            timeout=args.timeout,
        )
        runner = AgentRunner(
            ctx,
            client,
            role=role,
            agent_id=agent,
            system_prompt=args.system,
            max_steps=args.max_steps,
        )
        return to_plain(runner.run(task_text))

    gw = _open_gateway(args)

    if args.command == "resume":
        return gw.session_resume(
            scope=args.scope,
            window_before=args.before,
            window_after=args.after,
            recent_limit=args.recent,
            flagged_limit=args.flagged_limit,
            include_terms_in_window=not args.no_terms,
            include_recent=not args.no_recent,
            include_flagged=not args.no_flagged,
            include_next_window=not args.no_next_window,
            compact=args.compact,
        )

    if args.command == "info":
        return gw.project_info()

    if args.command == "flag":
        if args.subcommand == "define":
            allowed = [v.strip() for v in args.allowed.split(",") if v.strip()]
            return gw.flag_define(
                {
                    "name": args.name,
                    "value_type": args.value_type,
                    "allowed_values": allowed,
                    "category": args.category,
                    "description": args.desc,
                }
            )
        return gw.flag_list()

    if args.command == "attr":
        if args.subcommand == "define":
            default = _parse_scalar(args.default) if args.default is not None else None
            return gw.attr_define(
                {
                    "name": args.name,
                    "target_kind": args.target_kind,
                    "value_type": args.value_type,
                    "default": default,
                    "description": args.desc,
                }
            )
        return gw.attr_list()

    if args.command == "scope":
        if args.subcommand == "upsert":
            data: dict[str, Any] = {
                "slug": args.slug,
                "title": args.title,
                "kind": args.kind,
                "attributes": _parse_kv(args.attr),
            }
            if args.seq is not None:
                data["seq"] = args.seq
            if args.parent is not None:
                data["parent_slug"] = args.parent
            return gw.scope_upsert(data)
        return gw.scope_list()

    if args.command == "import":
        if args.file:
            return gw.unit_import(
                file_path=args.file,
                on_conflict=args.on_conflict,
                overwrite_target=args.overwrite_target,
                auto_define_flags=not args.no_auto_define_flags,
            )
        raw_stdin = sys.stdin.read()
        if args.jsonl:
            return gw.unit_import(
                jsonl_text=raw_stdin,
                on_conflict=args.on_conflict,
                overwrite_target=args.overwrite_target,
                auto_define_flags=not args.no_auto_define_flags,
            )
        return gw.unit_import(
            payload=json.loads(raw_stdin),
            on_conflict=args.on_conflict,
            overwrite_target=args.overwrite_target,
            auto_define_flags=not args.no_auto_define_flags,
        )

    if args.command == "ingest-text":
        return gw.ingest_text(
            args.file,
            args.scope,
            title=args.title,
            file_format=args.format,
            mode=args.mode,
            paragraph_break=args.paragraph_break,
            min_chars=args.min_chars,
            max_chars=args.max_chars,
            split_headings=args.split_headings,
            heading_level=args.heading_level,
            chapter_pattern=args.chapter_pattern,
            unit_pattern=args.unit_pattern,
            default_flags=_parse_flag_spec(args.flag),
            default_attributes=_parse_kv(args.attr) or None,
            on_conflict=args.on_conflict,
        )

    if args.command == "ingest-batch":
        return gw.ingest_batch(
            paths=args.files,
            glob_pattern=args.glob_pattern,
            scope_mode=args.scope_mode,
            scope=args.scope,
            file_format=args.format,
            mode=args.mode,
            paragraph_break=args.paragraph_break,
            min_chars=args.min_chars,
            max_chars=args.max_chars,
            split_headings=args.split_headings,
            heading_level=args.heading_level,
            chapter_pattern=args.chapter_pattern,
            unit_pattern=args.unit_pattern,
            default_flags=_parse_flag_spec(args.flag),
            default_attributes=_parse_kv(args.attr) or None,
            on_conflict=args.on_conflict,
        )

    if args.command == "unit":
        if args.subcommand == "get":
            return gw.unit_get(args.unit_id)
        if args.subcommand == "window":
            fields_arg = (
                [f.strip() for v in args.field for f in v.split(",") if f.strip()]
                if args.field
                else None
            )
            return gw.unit_window(
                args.unit_id,
                before=args.before,
                after=args.after,
                same_scope_only=args.same_scope,
                compact=args.compact,
                fields=fields_arg,
            )
        if args.subcommand == "next":
            return gw.unit_next(
                scope=args.scope,
                flag=args.flag,
                without_flag=args.without_flag,
                status=args.status,
                attr_filters=_parse_kv(args.attr) or None,
            )
        if args.subcommand == "list":
            fields_arg = (
                [f.strip() for v in args.field for f in v.split(",") if f.strip()]
                if args.field
                else None
            )
            return gw.unit_list(
                scope=args.scope,
                flag=args.flag,
                without_flag=args.without_flag,
                status=args.status,
                attr_filters=_parse_kv(args.attr) or None,
                order_by=args.order_by,
                limit=args.limit,
                offset=args.offset,
                compact=args.compact,
                paginated=args.paginated,
                fields=fields_arg,
                max_chars=args.max_chars,
                max_text_chars=args.max_text_chars,
            )
        if args.subcommand == "put":
            analysis_arg = (
                json.loads(args.analysis) if args.analysis is not None else _UNSET
            )
            return gw.unit_put(
                args.unit_id,
                target_text=_UNSET if args.target is None else args.target,
                notes=_UNSET if args.notes is None else args.notes,
                analysis=analysis_arg,
                merge_analysis=not args.no_merge_analysis,
                status=_UNSET if args.status is None else args.status,
                set_flags=_parse_flag_spec(args.flag),
                clear_flags=args.clear_flag,
                attributes=_parse_kv(args.attr) if args.attr else _UNSET,
                reason=args.reason,
                compact=args.compact,
            )
        if args.subcommand == "put-batch":
            raw_updates = (
                Path(args.file).read_text(encoding="utf-8")
                if args.file
                else sys.stdin.read()
            )
            parsed = json.loads(raw_updates)
            return gw.unit_put_batch(parsed, compact=not args.full)
        if args.subcommand == "flag":
            return gw.unit_flag(
                args.unit_ids,
                set_flags=_parse_flag_spec(args.set_flags),
                clear_flags=args.clear_flags,
                reason=args.reason,
            )
        if args.subcommand == "attr":
            return gw.unit_attr(args.unit_id, _parse_kv(args.pairs), merge=not args.replace)
        if args.subcommand == "history":
            return gw.unit_history(args.unit_id, limit=args.limit)
        if args.subcommand == "revert":
            return gw.unit_revert(args.unit_id, args.revision_id, mode=args.mode)
        if args.subcommand == "recent-revisions":
            return gw.unit_recent_revisions(
                scope=args.scope, unit_id=args.unit_id, limit=args.limit
            )

    if args.command == "summary":
        if args.subcommand == "put":
            return gw.summary_put(
                content=args.content,
                kind=args.kind,
                title=args.title,
                summary_id=args.summary_id,
                scope=args.scope,
                start_unit_id=args.start_unit,
                end_unit_id=args.end_unit,
            )
        if args.subcommand == "get":
            return gw.summary_get(args.summary_id)
        if args.subcommand == "list":
            return gw.summary_list(scope=args.scope, kind=args.kind, limit=args.limit)
        if args.subcommand == "delete":
            return gw.summary_delete(args.summary_id)

    if args.command == "entity":
        if args.subcommand == "put":
            return gw.entity_put(
                canonical_name=args.canonical_name,
                target_name=args.target,
                kind=args.kind,
                aliases=args.alias,
                voice_notes=args.voice,
                traits=_parse_kv(args.trait) or None,
                first_seen_unit_id=args.first_unit,
                entity_id=args.entity_id,
            )
        if args.subcommand == "get":
            return gw.entity_get(args.entity_id_or_name)
        if args.subcommand == "list":
            return gw.entity_list(kind=args.kind, limit=args.limit)
        if args.subcommand == "state-add":
            return gw.entity_state_add(
                args.entity_id_or_name,
                state_notes=args.notes,
                traits=_parse_kv(args.trait) or None,
                scope=args.scope,
                start_unit_id=args.start_unit,
                end_unit_id=args.end_unit,
            )
        if args.subcommand == "state-list":
            return gw.entity_state_list(args.entity_id_or_name)

    if args.command == "term":
        if args.subcommand == "put":
            return gw.term_put(
                source_term=args.source_term,
                target_term=args.target,
                aliases=args.alias,
                category=args.category,
                usage_notes=args.notes,
                case_sensitive=args.case_sensitive,
                locked=args.locked,
                scope=args.scope,
                term_id=args.term_id,
            )
        if args.subcommand == "put-batch":
            raw_terms = (
                Path(args.file).read_text(encoding="utf-8")
                if args.file
                else sys.stdin.read()
            )
            parsed = json.loads(raw_terms)
            return gw.term_put_batch(parsed, compact=not args.full)
        if args.subcommand == "get":
            return gw.term_get(args.term_id_or_source, scope=args.scope)
        if args.subcommand == "list":
            locked_filter = None if args.locked is None else (args.locked == "true")
            return gw.term_list(
                category=args.category,
                scope=args.scope,
                locked=locked_filter,
                limit=args.limit,
                compact=args.compact,
                paginated=args.paginated,
            )
        if args.subcommand == "lock":
            return gw.term_lock(
                args.term_id_or_source,
                locked=not args.unlock,
                scope=args.scope,
            )
        if args.subcommand == "scan":
            return gw.term_scan(
                text=args.text,
                unit_id=args.unit_id,
                before=args.before,
                after=args.after,
                scope=args.scope,
                include_entities=not args.no_entities,
                compact=args.compact,
            )

    if args.command == "search":
        if args.subcommand == "units":
            return_fields_arg = (
                [f.strip() for v in args.return_field for f in v.split(",") if f.strip()]
                if args.return_field
                else None
            )
            return gw.search_units(
                args.query,
                fields=args.field or ("source", "target", "notes", "analysis"),
                return_fields=return_fields_arg,
                scope=args.scope,
                flag=args.flag,
                without_flag=args.without_flag,
                status=args.status,
                attr_filters=_parse_kv(args.attr) or None,
                limit=args.limit,
                offset=args.offset,
                compact=args.compact,
                paginated=args.paginated,
                max_chars=args.max_chars,
                max_text_chars=args.max_text_chars,
            )
        if args.subcommand == "glossary":
            return gw.search_glossary(
                args.query, scope=args.scope, category=args.category, limit=args.limit
            )
        if args.subcommand == "summaries":
            return gw.search_summaries(
                args.query, scope=args.scope, kind=args.kind, limit=args.limit
            )
        if args.subcommand in ("index", "semantic"):
            from sarcinator.services.embeddings import create_embedding_provider

            provider = create_embedding_provider(
                args.provider,
                model=args.model,
                api_key=args.api_key,
                base_url=args.base_url,
            )
            if args.subcommand == "index":
                return gw.search_index(
                    provider,
                    entity_type=args.entity_type,
                    field=args.field,
                    scope=args.scope,
                )
            return gw.search_semantic(
                args.query,
                provider=provider,
                entity_type=args.entity_type,
                field=args.field,
                limit=args.limit,
            )

    if args.command == "export":
        return gw.export_run(
            scope=args.scope,
            glossary=args.glossary,
            memory=args.memory,
            all_items=args.all_items,
        )

    raise ValueError(f"Unhandled command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = _dispatch(args)
        if result is not None:
            _emit(result, as_json=args.json, minify=bool(getattr(args, "compact", False)))
        return 0
    except (SarcinatorError, ValueError, json.JSONDecodeError) as exc:
        err_payload = {"error": type(exc).__name__, "message": str(exc)}
        if args.json:
            print(json.dumps(err_payload, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"Error ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
