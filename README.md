# Sarcinator

A composable workbench for long-form translation, monolingual editing, and structured textual analysis, built with Python and SQLite.

Sarcinator exposes composable primitives—ordered source/target units, structured per-unit analysis facets, workflow presets (`translation`, `editing`, `analysis`), progress and revisit flags, custom attributes, scoped summaries, entity cards, CJK-safe & inflectional glossary scanning, bilingual/full-text search, and automatic Markdown/JSON export—through a shared core behind a CLI, a role-scoped MCP server, and a Python API.

## Capabilities

- **Workflow Presets (`translation` | `editing` | `analysis`) + Structured Analysis**: Configure `[project].workflow` at `init` to adapt initial statuses (`untranslated`/`unedited`/`unannotated`), progress flags (`translated`/`edited`/`annotated`), missing-target placeholders, and side-by-side export directories (`exports/bilingual/`, `exports/parallel/`, `exports/commentary/`). Units support a first-class, FTS5-indexed, revision-tracked `analysis` JSON object (`unit.analysis` + `[analysis].fields` ordering) alongside `notes` and `target_text`.
- **SQLite Source of Truth + Auto-Export**: Backed by SQLAlchemy Core and `.sarcinator/sarcinator.db`, incrementally materializing touched scopes, `glossary.md`, `summaries.md`, companion target docs (`target_summary_kinds`, optionally linked via `target_summary_links` or inlined via `inline_target_summary_kinds`), summary-anchored/attribute section headings, breaks, nested Table of Contents, and optional combined multi-scope target output (`target_section_heading_kinds`, `target_section_breaks`, `target_heading_attr`, `target_break_flag`, `target_toc`, `target_toc_collapsible`, `target_toc_title`, `target_combined_file`), and structured JSON snapshots into `exports/` (with optional inline prose notes, structured analysis, flag notes, and unit label headings via `include_notes_in_target`, `include_analysis_in_target`, `include_flag_notes_in_target`, `include_flag_notes_in_bilingual`, and `target_unit_label_attr`).
- **Bring-Your-Own & Batch Ingestion**: Exposes a canonical JSON/JSONL import contract (`scope.upsert` and `unit.import`, including `on_conflict="replace"` to cleanly re-ingest scopes). Starter `.txt` and `.md` helpers (`ingest-text` and multi-file `ingest-batch` via `paths` or `glob_pattern`) support `paragraph` (with automatic single-newline fallback via `paragraph_break="auto"|"double"|"single"`), `line`, `char_budget`, and `whole` unit modes, plus `--unit-pattern` regex splitting.
- **Zero-Ingestion Memory Mode**: Summaries, entities, and glossary terms have no mandatory dependency on ingested units—an agent can initialize a project and manage a story bible and termbase immediately.
- **CJK & Inflected-Language Retrieval**: Uses dual SQLite FTS5 indexing (`unicode61` and `trigram`, with automatic `LIKE` fallback for 1-2 character CJK queries), longest-match term/entity scanning supporting CJK substrings, Unicode word boundaries, `*` stem wildcards (e.g. `consul*`, `re* public*`), and `re:` regex aliases, plus paginated/budgeted `search_units` and `unit_list` (`offset`, `next_offset`, `compact`, `fields`/`return_fields`, `max_text_chars`, and `max_chars` to prevent token overflow in large scopes) and an extensible `EmbeddingProvider` protocol for semantic search.
- **Session Resume, Flags & Revisions**: Built-in progress/attention flags (`translated`, `reviewed`, `locked`, `needs_revisit`, `source_typo`, etc.) plus custom flags/attributes, one-call `session_resume` (`sarcinator resume`, defaulting `attention_flags` to any unit carrying a non-terminal flag and supporting `--compact`, `--no-recent`, `--no-flagged`, `--no-next-window`), `handoff` summaries, `unit_put_batch` / `unit put-batch` and `term_put_batch` / `term put-batch` (single transaction + single `on_write` export), `compact` & paginated list responses, `order_by="updated_at_desc"` / `unit_recent_revisions`, and append-only `unit_revisions` with `undo` / `restore` revert modes.
- **Role-Scoped Access**: Defaults to `admin` for solo workflows; supports scoped roles (`lookahead`, `glossary_curator`, `translator`, `editor`, or custom roles in `sarcinator.toml`) across both CLI and MCP.

## Requirements

- Python 3.12+
- `uv` (recommended)

## Installation

From the repository root:

```bash
# Core install (CLI + MCP server)
uv sync

# With optional LiteLLM extra for multi-provider `sarcinator run` and embeddings
uv sync --extra llm
```

To install the `sarcinator` command globally via `uv`:

```bash
uv tool install .
# Or with LiteLLM multi-provider support:
uv tool install ".[llm]"
```

## Quick Start (CLI)

Note: Global options (`--project`, `--role`, `--agent`, `--json`) are placed before the subcommand.

```bash
# 1. Initialize a workspace (with optional custom flags/attributes and target export options)
sarcinator init ./my_novel --source-lang ja --target-lang en \
  --flag "system_msg:LitRPG status window" \
  --attr "speaker:string:narrator"
# For scholarly/annotated target exports with unit labels & notes:
# sarcinator init ./brutus --source-lang la --target-lang en --include-notes-in-target --target-label-attr section
# For structured analysis/commentary projects (e.g. philosophy/close reading):
# sarcinator init ./investigations --source-lang en --target-lang en --workflow analysis --analysis-field argument --analysis-field key_terms --analysis-field cross_refs
# For long prose scopes with anchored section headings, scene breaks, and a collapsible Table of Contents:
# sarcinator init ./goriot --source-lang fr --target-lang en --target-section-heading-kind recap --target-section-breaks --target-toc --target-toc-collapsible

# 2a. Import structured JSON/JSONL from your own parser
sarcinator --project ./my_novel import --file ./chapters.jsonl --on-conflict update

# 2b. Or use starter .txt / .md helpers (single file or multi-file batch, optional --unit-pattern / --on-conflict replace)
sarcinator --project ./my_novel ingest-text ./ch01.txt --scope ch01 --title "Chapter 1"
sarcinator --project ./my_novel ingest-batch --glob "chapters/*.txt" --scope-mode per_file --on-conflict replace

# 3. Bootstrap a session in one call, or inspect next unit & window
sarcinator --project ./my_novel --json resume --scope ch01 --compact
sarcinator --project ./my_novel --json unit next --without-flag translated
sarcinator --project ./my_novel --json unit window ch01.u0001 --before 3 --after 3 --compact

# 4. Manage glossary terms (single or batch, '*' stem wildcards and 're:' regexes) and scan text
sarcinator --project ./my_novel term put "魔法学院" --target "Magic Academy" --locked
sarcinator --project ./my_novel --json term put-batch --file ./terms.json
sarcinator --project ./my_novel --json term scan --unit ch01.u0001 --compact

# 5. Write translations (single or atomic batch), mark flags, check recent edits, and search back
sarcinator --project ./my_novel unit put ch01.u0001 \
  --target "They reached the Magic Academy." \
  --flag translated --flag needs_revisit --compact
sarcinator --project ./my_novel --json unit put-batch --file ./updates.json
sarcinator --project ./my_novel --json unit list --order-by updated_at_desc --limit 5 --compact --paginated --max-chars 16000
sarcinator --project ./my_novel --json unit recent-revisions --limit 10
sarcinator --project ./my_novel --json search units "Magic Academy" --compact --paginated --max-text-chars 160 --limit 10 --offset 0

# 6. Leave a handoff note for the next session and trigger a full manual export if needed
sarcinator --project ./my_novel summary put --kind handoff --scope ch01 --title "Session 1" --content "Finished u0001; next is u0002."
sarcinator --project ./my_novel export --all
```

### Summaries & Glossary Only (No Ingestion)

```bash
sarcinator init ./story_bible --source-lang ja --target-lang en
sarcinator --project ./story_bible summary put --kind lookahead --title "Arc 1" --content "Key plot notes..."
sarcinator --project ./story_bible term put "銀の指輪" --target "Silver Ring"
sarcinator --project ./story_bible --json term scan --text "エルナは銀の指輪を見た。"
```

### Target Export Formatting (`sarcinator.toml` `[export]`)

Edits to `[export]` in `sarcinator.toml` hot-reload automatically on every export or `project_info` call while keeping `exports/bilingual/<scope>.md` and JSON snapshots strictly 1:1 with SQLite units:

```toml
[export]
mode = "on_write"
include_notes_in_target = false
include_flag_notes_in_target = false
include_flag_notes_in_bilingual = false
include_analysis_in_target = false        # Render structured unit.analysis facets in target MD (true by default for workflow="analysis")
parallel_dir = ""                         # Override side-by-side export dir (defaults to bilingual / parallel / commentary by workflow)
target_unit_label_attr = ""                 # Optional per-unit heading, e.g. "section" -> ### [1]
target_summary_kinds = ["introduction"]     # Companion files in exports/target/<id|kind|title>.md
target_summary_links = true                 # Link companion files below # <Scope Title>
inline_target_summary_kinds = []            # Embed matching summaries at the top before ---
target_section_heading_kinds = ["recap"]    # Inject ##/### headings above summary.start_unit_id
target_section_breaks = true                # Emit --- dividers between anchored/attributed sections
target_heading_attr = ""                    # Emit ## <attr> whenever a unit attribute changes
target_break_flag = ""                      # Emit --- above units carrying this truthy flag
target_toc = true                           # Prepend nested GFM/VS Code anchor TOC under title/links
target_toc_collapsible = true               # Wrap TOC in <details><summary>...</summary></details>
target_toc_title = "Contents"
target_combined_file = ""                   # Optional single combined file in exports/target/, e.g. "book.md"
```

## MCP Server Setup

Sarcinator runs an MCP server (`stdio` by default) that filters exposed tools and enforces field/lock restrictions according to `--role`.

### Single-Agent Setup (`admin`)

Use this in Antigravity, Kiro, Claude Desktop, or Cursor when one agent handles all tasks:

```json
{
  "mcpServers": {
    "sarcinator": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "D:/AI/tools/translation_harness",
        "sarcinator",
        "--project",
        "D:/path/to/my_novel",
        "--role",
        "admin",
        "mcp"
      ]
    }
  }
}
```

If `sarcinator` is installed globally (`uv tool install .`), you can configure it once **without `--project`**—the MCP server auto-detects the workspace from MCP `roots/list` (including `roots/list_changed`) and exposes `project_open`, `project_init`, and `ingest_text` (plus optional `project_root` write guards):

```json
{
  "mcpServers": {
    "sarcinator": {
      "command": "sarcinator",
      "args": ["mcp"]
    }
  }
}
```

Or pin a specific project directory and role explicitly:

```json
{
  "mcpServers": {
    "sarcinator": {
      "command": "sarcinator",
      "args": [
        "--project",
        "D:/path/to/my_novel",
        "--role",
        "admin",
        "mcp"
      ]
    }
  }
}
```

### Multi-Agent Role-Scoped Setup

You can mount separate MCP servers with distinct roles so each agent only sees the tools and data fields it needs:

```json
{
  "mcpServers": {
    "sarcinator-lookahead": {
      "command": "sarcinator",
      "args": [
        "--project",
        "D:/path/to/my_novel",
        "--role",
        "lookahead",
        "mcp"
      ]
    },
    "sarcinator-translator": {
      "command": "sarcinator",
      "args": [
        "--project",
        "D:/path/to/my_novel",
        "--role",
        "translator",
        "mcp"
      ]
    },
    "sarcinator-editor": {
      "command": "sarcinator",
      "args": [
        "--project",
        "D:/path/to/my_novel",
        "--role",
        "editor",
        "mcp"
      ]
    }
  }
}
```

### HTTP / SSE Transport (Optional)

For clients that connect over HTTP instead of `stdio`:

```bash
sarcinator --project ./my_novel --role editor mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

### Agent Skill (`SKILL.md`)

A workspace skill is included at `.agents/skills/sarcinator/SKILL.md` (with detailed CLI/tool examples in `.agents/skills/sarcinator/references/cli_and_tools.md`, and also exposed directly by the MCP server as `sarcinator://skill` and `sarcinator://skill/cli-and-tools` resources) to guide agents on composing `session_resume`, `unit_window`, `term_scan`, `summary_put` (`handoff` / `lookahead` / `recap` / `style`), paginated `unit_list`/`search_units` sweeps, and revisit flags across both MCP and CLI modes.

## Optional API-Key Runner & Semantic Search

If you prefer running an agent directly with an API key (instead of via Antigravity/Kiro/MCP), use `sarcinator ... run`. By default (`--provider auto`), Sarcinator uses `litellm` when the optional `[llm]` extra is installed (supporting OpenAI, Anthropic, Gemini, OpenRouter, Ollama, Bedrock, etc. via standard LiteLLM model names), and falls back to a zero-dependency OpenAI-compatible HTTP client (`--provider openai-compat`) otherwise:

```bash
# Multi-provider via LiteLLM (`uv sync --extra llm`)
export ANTHROPIC_API_KEY="sk-ant-..."
sarcinator --project ./my_novel --role translator --json run \
  --model anthropic/claude-sonnet-4-5 \
  --task "Translate the next 5 untranslated units in ch01 and scan glossary terms first."

export GEMINI_API_KEY="..."
sarcinator --project ./my_novel --role lookahead --json run \
  --model gemini/gemini-2.5-flash \
  --task "Read ch01 units and write a lookahead summary."

# Zero-dependency OpenAI-compatible or local Ollama endpoint (no `[llm]` extra required)
sarcinator --project ./my_novel --role translator --json run \
  --provider openai-compat --base-url http://localhost:11434/v1 --model qwen2.5:14b \
  --task "Translate ch01.u0001 and flag uncertain honorifics with needs_revisit."

# Optional semantic search indexing and querying
sarcinator --project ./my_novel search index --model text-embedding-3-small --field source_text
sarcinator --project ./my_novel --json search semantic "ancient magic academy" --model text-embedding-3-small
```

## Built-in Role Presets

Roles are configured in `sarcinator.toml` under `[roles]` and can be customized per project:

| Role | Exposed Scope | Key Restrictions |
| :--- | :--- | :--- |
| `admin` | Full toolset (`*`) | None (default role) |
| `lookahead` | Source units, summaries, entities, glossary read | `target_text` and `notes` stripped; write tools hidden |
| `glossary_curator` | Source/target read, glossary, entities | Cannot edit units or summaries |
| `translator` | Read units/memory, write drafts, flags, glossary | Cannot overwrite `locked` units or set `reviewed`/`locked` |
| `editor` | Draft + final unit edits, locks, summaries, exports | Cannot run schema definitions or imports |

## Development

```bash
uv sync --dev
uv run pytest -v
```
