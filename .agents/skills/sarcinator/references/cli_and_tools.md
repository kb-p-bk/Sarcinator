# Sarcinator Tool & CLI Reference

## MCP Tools (Underscore Names)

- **Session & Progress:** `session_resume`, `project_info`, `project_open`, `project_init`, `flag_define`, `flag_list`, `attr_define`, `attr_list`
- **Scopes & Import:** `scope_upsert`, `scope_list`, `unit_import`, `ingest_text`, `ingest_batch`
- **Units, Flags & Revisions:** `unit_get`, `unit_window`, `unit_next`, `unit_list`, `unit_put`, `unit_put_batch`, `unit_flag`, `unit_attr`, `unit_history`, `unit_recent_revisions`, `unit_revert`
- **Summaries & Entities:** `summary_put`, `summary_get`, `summary_list`, `summary_delete`, `entity_put`, `entity_get`, `entity_list`, `entity_state_add`, `entity_state_list`
- **Glossary & CJK Scanner:** `term_put`, `term_put_batch`, `term_get`, `term_list`, `term_lock`, `term_scan`
- **Search & Export:** `search_units`, `search_glossary`, `search_summaries`, `export_run`

## Built-in Unit Flags

- **Progress:** `translated`, `edited`, `annotated`, `reviewed`, `locked`
- **Attention / Revisit:** `needs_revisit`, `uncertain_term`, `honorific_check`, `style_polish`, `continuity_check`, `source_typo`
- Custom flags can be declared at `init`, in `unit_import` (`flag_definitions`), via `flag_define`, or ad-hoc on `unit_put` / `unit_flag`.

## Common CLI Equivalents

Global flags must precede the subcommand:

```bash
sarcinator --project <dir> --role <role> --json resume --scope ch01 --compact [--no-recent] [--no-flagged] [--no-next-window]
sarcinator --project <dir> --role <role> --json info
sarcinator --project <dir> --json unit next --without-flag translated
sarcinator --project <dir> --json unit window ch01.u0005 --before 5 --after 3 --compact --field id,target_text
sarcinator --project <dir> --json unit list --flag needs_revisit --compact --paginated --limit 20 --offset 0 --max-chars 20000 --max-text-chars 160
sarcinator --project <dir> --json unit list --order-by updated_at_desc --limit 10 --compact
sarcinator --project <dir> --json unit recent-revisions --limit 10
sarcinator --project <dir> --json unit put ch01.u0005 --target "..." --analysis '{"argument":"...","key_terms":["..."]}' --flag translated --flag needs_revisit --compact
sarcinator --project <dir> --json ingest-batch --glob "chapters/*.txt" --scope-mode per_file --paragraph-break auto --on-conflict replace
sarcinator --project <dir> --json unit put-batch --file ./batch_updates.json   # pass --full to disable compact return
sarcinator --project <dir> --json term put-batch --file ./batch_terms.json     # pass --full to disable compact return
sarcinator --project <dir> --json unit flag ch01.u0005 --clear needs_revisit --set reviewed
sarcinator --project <dir> --json term scan --unit ch01.u0005 --before 2 --after 2 --compact
sarcinator --project <dir> --json term scan --text "raw CJK or Latin passage"
sarcinator --project <dir> --json search units "query" --field source --field target --compact --paginated --limit 10 --offset 0 --max-text-chars 160
sarcinator --project <dir> --json summary put --kind handoff --scope ch01 --title "Handoff" --content "..."
sarcinator --project <dir> --json summary put --kind lookahead --scope ch02 --title "Ch 2" --content "..."
sarcinator --project <dir> --json export --all
```

### Glossary Inflection Patterns (`aliases`)
For inflected languages (Latin, Greek, etc.), `term_put(..., aliases=[...])` supports:
- **Stem wildcards (`*`):** `"consul*"` matches `consul`, `consulis`, `consulem`, `consulibus`; multi-word `"re* public*"` matches `res publica`, `rei publicae`, `rem publicam`, `re publica`.
- **Regex (`re:...`):** `"re:pontif(?:ex|ic\\w*)"` for irregular stems.
- Spaced scripts (including diacritics) automatically enforce Unicode word boundaries so `res` will not match inside `praesertim` or `oratores`.

### Export Configuration (`sarcinator.toml` `[export]`)
- `mode = "on_write" | "manual"`
- `include_notes_in_target = true|false` (renders `unit.notes` as `> ` blockquotes in `exports/target/<scope>.md`)
- `include_flag_notes_in_target = true|false` and `include_flag_notes_in_bilingual = true|false` (surface non-empty flag notes such as `source_typo` / `textual_crux` without duplicating into `unit.notes`; `sarcinator.toml` edits hot-reload automatically on export or `project_info`)
- `include_analysis_in_target = true|false` and `parallel_dir = ""` (render structured `unit.analysis` facets in target Markdown exports—auto-enabled when `workflow = "analysis"`—and optionally override the side-by-side export directory from `bilingual`/`parallel`/`commentary`)
- `[analysis].fields = ["argument", "key_terms", "cross_refs"]` (optional display order for structured analysis facets)
- `target_unit_label_attr = "<attr>"` (renders section/unit headings in target exports)
- `target_summary_kinds = ["introduction", "translator_approach"]` (exports matching SQLite `summary_put` entries as companion Markdown files next to `exports/target/<scope>.md` without altering the translated scope file or unit counts; named by explicit `summary_id` when not `sum_*`, else unique `kind`, else lowercased `title`)
- `target_summary_links = true|false` (adds clickable `./<companion>.md` navigation links right below `# <Scope Title>` in `exports/target/<scope>.md`)
- `inline_target_summary_kinds = ["translator_approach", "introduction"]` (embeds matching SQLite summaries in that order at the top of `exports/target/<scope>.md` while keeping bilingual/JSON exports 1:1)
- `target_section_heading_kinds = ["recap"]` (or `["chapter", "recap"]`: whenever a unit matches a summary's `start_unit_id`, renders `## <summary.title>`—or `##`, `###`, `####` by kind list order—right above that unit in `exports/target/<scope>.md`; updates live on `summary_put`/`summary_delete`)
- `target_section_breaks = true|false` (emits `---` above units that introduce a section heading after earlier units, avoiding leading breaks under `# <Scope Title>` or duplicating `inline_target_summary_kinds` dividers)
- `target_heading_attr = "<attr>"` (renders `## <attr_val>` above a unit whenever that unit attribute is non-empty and changes from the previous unit)
- `target_break_flag = "<flag>"` (emits `---` above any unit carrying that flag with a truthy value after earlier units, deduplicated with `target_section_breaks`)
- `target_toc = true|false` (when `target_section_heading_kinds` or `target_heading_attr` emits headings, prepends a nested GFM/VS Code anchor Table of Contents under `# <Scope Title>` / `target_summary_links`)
- `target_toc_collapsible = true|false` and `target_toc_title = "Contents"` (wraps the TOC in `<details><summary>...</summary>...</details>` when collapsible, or renders `## <target_toc_title>` otherwise)
- `target_combined_file = "book.md"` (concatenates all ordered scopes into a single Markdown file `exports/target/<filename>` with `# <Project Title>`, `## <Scope Title>` chapters, nested TOC, and anchored/attributed subheadings while keeping per-scope SQLite tracking and exports intact)

## Canonical JSON Import Shape

External parsers feed `unit_import` or `sarcinator import --file <path.json|jsonl>`:

```json
{
  "flag_definitions": [{"name": "system_window", "category": "custom"}],
  "attr_definitions": [{"name": "speaker", "target_kind": "unit", "value_type": "string"}],
  "scope": {"slug": "ch01", "title": "Chapter 1", "kind": "chapter", "seq": 1},
  "units": [
    {
      "seq": 1,
      "source_text": "...",
      "attributes": {"speaker": "Narrator"},
      "flags": ["system_window"]
    }
  ]
}
```
