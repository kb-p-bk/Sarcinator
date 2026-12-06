# Sarcinator

A composable translation workbench for long-form and CJK texts, built with Python and SQLite.

## Overview

Sarcinator provides transport-agnostic translation primitives—ordered bilingual units, progress/revisit flags, custom attributes, scoped summaries, glossary matching, bilingual full-text search, and automatic Markdown/JSON export—accessible via CLI, MCP server, or Python API.

## Planned Capabilities

- **SQLite State + Auto-Export**: Units, flags, revisions, summaries, entities, and glossary stored in SQLite with incremental `.md` and `.json` materialization.
- **CJK-Ready Retrieval**: Dual FTS5 indexing (`unicode61` and `trigram`) plus longest-match glossary scanning and an extensible semantic search interface.
- **Bring-Your-Own Ingestion**: Canonical JSON/JSONL import contract (`scope.upsert` / `unit.import`) alongside optional `.txt` and `.md` starter helpers.
- **Role-Scoped Access**: Optional capability profiles (e.g. `lookahead`, `translator`, `editor`, `admin`) enforced across CLI and MCP adapters.

## Requirements

- Python 3.12+
- `uv` (recommended)

## Status

Architecture specification drafted; core implementation in progress.
