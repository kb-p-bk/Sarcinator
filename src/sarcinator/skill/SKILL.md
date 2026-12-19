---
name: sarcinator
description: >-
  Use this skill when translating, reviewing, summarizing, or managing glossaries,
  units, flags, and narrative memory with the Sarcinator translation workbench via
  MCP tools or the sarcinator CLI.
---

# Sarcinator Translation Workbench

Sarcinator exposes composable translation primitives backed by SQLite (with automatic Markdown/JSON export to `exports/`). Use the tools directly—or string them together—according to your active role and task.

## Operating Modes

1. **MCP Tools (Preferred when attached):** Use the `sarcinator-*` MCP tools directly (`unit_next`, `unit_window`, `term_scan`, `unit_put`, `summary_put`, `search_units`, etc.). Only tools permitted for your configured `--role` are exposed.
2. **CLI Fallback:** If MCP is unavailable, invoke `sarcinator` with `--json` for structured output. Place global flags **before** the subcommand:
   `sarcinator --project <dir> --role <role> --json <command> ...`

See [cli_and_tools.md](./references/cli_and_tools.md) for the complete tool and CLI reference.

## Composable Workflows

### 0. Starting or Resuming a Session
- **Open / Init Workspace (when MCP started without `--project`):** Sarcinator auto-detects a single workspace containing `sarcinator.toml` from MCP `roots/list` (re-detecting on `roots/list_changed` and unbinding stale workspaces when the active IDE folder has no `sarcinator.toml`), or you can inspect/bind explicitly with `project_info()`, `project_open(path=...)`, and `project_init(path=..., source_lang=..., target_lang=..., workflow="translation"|"editing"|"analysis", analysis_fields=[...])` (plus `ingest_text` / `ingest_batch` to ingest `.txt`/`.md` sources purely via MCP).
- **Multi-Project Safety Guard:** Pass optional `project_root="<expected root>"` on write/resume calls (`unit_put`, `unit_put_batch`, `term_put_batch`, `summary_put`, `session_resume`, `export_run`, etc.) whenever working across multiple projects so writes fail safely if a switch didn't occur.
- **Start:** Call `session_resume(scope=..., compact=True)` first. In a single call it returns progress counts, `handoff` / `style` / `recap` / `lookahead` summaries, recently modified units and revisions (`updated_at DESC`), flagged attention units (index-only `{id, seq, status, flags, attributes}` in `compact=True` mode; by default matching any non-terminal flag outside `translated`/`reviewed`/`locked`), the next untranslated unit with its context window, and matched glossary/entity terms. Use `include_recent=False`, `include_flagged=False`, or `include_next_window=False` when doing dedicated passes.
- **Checkpoint / End of Session:** Save translator handoff notes separately from story recaps with `summary_put(kind="handoff", title="Session handoff", content="...")` (mentioning where you stopped, draft/reviewed status, and open questions).

### 1. Look-Ahead Summarization (`lookahead` or `admin`)
- Inspect upcoming source text with `unit_list` or `unit_window(unit_id, before=..., after=...)`.
- Record plot threads, foreshadowing, or chapter recaps with `summary_put(kind="lookahead" | "recap" | "style", ...)`.
- Track characters, factions, locations, voice/register, and timeline changes with `entity_put` and `entity_state_add`.

### 2. Context-Aware Translation (`translator` or `admin`)
1. Pick the next work item: `unit_next(without_flag="translated", scope=...)` (or `unit_list(flag="needs_revisit")`).
2. Read surrounding context: `unit_window(unit_id, before=5, after=3, compact=True)` (pass `fields=["id", "seq", "target_text"]` when sweeping notes/review only).
3. Retrieve relevant terminology and character cards automatically: `term_scan(unit_id=..., before=2, after=2, compact=True)` (pass `compact=True` on wide windows to drop term aliases/timestamps).
4. Check existing recaps, handoff notes, and look-ahead summaries (`summary_list`) or search prior occurrences (`search_units`, `search_glossary`).
5. Write translations or notes:
   - Single unit: `unit_put(..., compact=True)` (supports `target_text`, `notes`, structured `analysis={...}` dict with `merge_analysis=True`, `status`, `set_flags`, `attributes`; returns `{id, seq, status, flags}`).
   - Multi-unit / multi-term batches: `unit_put_batch(updates=[...])` and `term_put_batch(terms=[...])` execute all non-empty updates in one transaction and trigger a single `on_write` export.
   - Progress flags match your project's `workflow`: `translated` (`translation`), `edited` (`editing`), or `annotated` (`analysis`), with matching statuses (`untranslated`/`unedited`/`unannotated`, `draft`, `translated`/`edited`/`annotated`, `reviewed`, `locked`).
   - Add attention flags such as `needs_revisit`, `uncertain_term`, `honorific_check`, `style_polish`, `continuity_check`, `source_typo`, or custom flags (with optional `{"flag_name": {"note": "..."}}`) whenever something needs a second pass.
   - For large scopes or sweeps (e.g. `unit_list` or `search_units`), pass `compact=True` (minified JSON without timestamps/expanded flag metadata), optional `fields=[...]` / `return_fields=[...]` (e.g. `["id", "seq", "target_text", "attributes"]`), optional `max_text_chars=160` for snippet previews, and paginate via `offset` / `next_offset`. In MCP mode, `unit_list` and `search_units` default to `paginated=True` and `max_chars=20000`, automatically capping a page before exceeding output limits and returning `has_more`, `next_offset`, and `truncated_by_budget=True` when more pages remain.

### 3. Editorial Review & Locking (`editor` or `admin`)
- Query flagged items: `unit_list(flag="needs_revisit")` or `unit_list(status="draft")`.
- Verify consistency across chapters with `search_units` and `term_list`.
- Finalize approved units via `unit_put(..., status="locked", set_flags=["reviewed", "locked"], clear_flags=["needs_revisit"])`.
- Lock verified glossary entries with `term_lock` (or `term_put(..., locked=True)` / `term_put_batch`).
- Use `unit_history` and `unit_revert` if an edit needs to be rolled back.

### 4. Memory-Only / Zero-Ingestion Mode
- You do **not** need to ingest units first. `summary_put`, `entity_put`, `term_put`, `term_put_batch`, `term_scan(text=...)`, `search_glossary`, and `search_summaries` all work with zero ingested units and auto-export `exports/glossary.md`, `exports/summaries.md`, and `exports/json/`.

## Verification & Export Config

- Check project status, counts by status/flag, active `[export]` settings (`project.export`), and role permissions with `project_info` (CLI: `sarcinator --json info`).
- Confirm materialized outputs in `exports/` (`target/`, `bilingual/`, `glossary.md`, `summaries.md`, `json/`), or trigger a full sync with `export_run(all_items=True)`.
- Optional `[export]` flags in `sarcinator.toml` (`include_notes_in_target`, `include_flag_notes_in_target`, `include_flag_notes_in_bilingual`, `target_unit_label_attr`, `target_summary_kinds`, `inline_target_summary_kinds`, `target_summary_links`, `target_section_heading_kinds`, `target_section_breaks`, `target_heading_attr`, `target_break_flag`, `target_toc`, `target_toc_collapsible`, `target_toc_title`) hot-reload automatically whenever `sarcinator.toml` changes on disk; use `target_summary_kinds` for standalone companion `.md` files next to `exports/target/<scope>.md`, `target_summary_links = true` to link them, `inline_target_summary_kinds` to embed frontmatter at the top, or `target_section_heading_kinds` (with `target_section_breaks`, `target_heading_attr`, `target_break_flag`, and `target_toc`) to render in-chapter scene/chapter headings, `---` breaks, and a nested GFM anchor Table of Contents directly inside `exports/target/<scope>.md` while keeping SQLite units 1:1.
