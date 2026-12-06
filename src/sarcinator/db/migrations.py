"""Versioned SQLite schema migrations including dual FTS5 indexes."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from sarcinator.db.connection import transaction

CURRENT_SCHEMA_VERSION = 1


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fts_sync_triggers(
    table: str,
    fts_table: str,
    columns: list[str],
) -> str:
    """Build INSERT/UPDATE/DELETE triggers to keep an external-content FTS5 table in sync."""
    col_list = ", ".join(columns)
    new_vals = ", ".join(f"NEW.{c}" for c in columns)
    old_vals = ", ".join(f"OLD.{c}" for c in columns)
    return f"""
CREATE TRIGGER IF NOT EXISTS trg_{fts_table}_ai AFTER INSERT ON {table} BEGIN
    INSERT INTO {fts_table}(rowid, {col_list}) VALUES (NEW.rowid, {new_vals});
END;

CREATE TRIGGER IF NOT EXISTS trg_{fts_table}_ad AFTER DELETE ON {table} BEGIN
    INSERT INTO {fts_table}({fts_table}, rowid, {col_list}) VALUES ('delete', OLD.rowid, {old_vals});
END;

CREATE TRIGGER IF NOT EXISTS trg_{fts_table}_au AFTER UPDATE ON {table} BEGIN
    INSERT INTO {fts_table}({fts_table}, rowid, {col_list}) VALUES ('delete', OLD.rowid, {old_vals});
    INSERT INTO {fts_table}(rowid, {col_list}) VALUES (NEW.rowid, {new_vals});
END;
"""


_MIGRATION_V1_TABLES = """
CREATE TABLE IF NOT EXISTS project_meta (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scopes (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    parent_id TEXT REFERENCES scopes(id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT 'chapter',
    title TEXT NOT NULL DEFAULT '',
    seq INTEGER NOT NULL DEFAULT 0,
    attributes_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS units (
    id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    source_text TEXT NOT NULL,
    target_text TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'untranslated',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(scope_id, seq)
);

CREATE TABLE IF NOT EXISTS flag_definitions (
    name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    value_type TEXT NOT NULL DEFAULT 'bool',
    allowed_values_json TEXT NOT NULL DEFAULT '[]',
    category TEXT NOT NULL DEFAULT 'custom',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attr_definitions (
    name TEXT PRIMARY KEY,
    target_kind TEXT NOT NULL DEFAULT 'unit',
    value_type TEXT NOT NULL DEFAULT 'string',
    description TEXT NOT NULL DEFAULT '',
    default_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS unit_flags (
    unit_id TEXT NOT NULL REFERENCES units(id) ON DELETE CASCADE,
    flag_name TEXT NOT NULL REFERENCES flag_definitions(name) ON DELETE CASCADE,
    value_json TEXT NOT NULL DEFAULT 'true',
    note TEXT NOT NULL DEFAULT '',
    set_by_agent TEXT NOT NULL DEFAULT 'user',
    set_by_role TEXT NOT NULL DEFAULT 'admin',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (unit_id, flag_name)
);

CREATE TABLE IF NOT EXISTS unit_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_id TEXT NOT NULL REFERENCES units(id) ON DELETE CASCADE,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    reason TEXT NOT NULL DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT 'user',
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS summaries (
    id TEXT PRIMARY KEY,
    scope_id TEXT REFERENCES scopes(id) ON DELETE CASCADE,
    start_unit_id TEXT REFERENCES units(id) ON DELETE SET NULL,
    end_unit_id TEXT REFERENCES units(id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT 'recap',
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'user',
    updated_role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    target_name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'character',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    voice_notes TEXT NOT NULL DEFAULT '',
    traits_json TEXT NOT NULL DEFAULT '{}',
    first_seen_unit_id TEXT REFERENCES units(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_states (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    scope_id TEXT REFERENCES scopes(id) ON DELETE CASCADE,
    start_unit_id TEXT REFERENCES units(id) ON DELETE SET NULL,
    end_unit_id TEXT REFERENCES units(id) ON DELETE SET NULL,
    state_notes TEXT NOT NULL DEFAULT '',
    traits_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS glossary_terms (
    id TEXT PRIMARY KEY,
    source_term TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    aliases_text TEXT NOT NULL DEFAULT '',
    target_term TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'general',
    usage_notes TEXT NOT NULL DEFAULT '',
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    locked INTEGER NOT NULL DEFAULT 0,
    scope_id TEXT REFERENCES scopes(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    chunk_field TEXT NOT NULL,
    model TEXT NOT NULL,
    dims INTEGER NOT NULL,
    vector_blob BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_type, entity_id, chunk_field, model)
);

CREATE INDEX IF NOT EXISTS idx_scopes_seq ON scopes(seq);
CREATE INDEX IF NOT EXISTS idx_units_scope_seq ON units(scope_id, seq);
CREATE INDEX IF NOT EXISTS idx_units_status ON units(status);
CREATE INDEX IF NOT EXISTS idx_unit_flags_name ON unit_flags(flag_name);
CREATE INDEX IF NOT EXISTS idx_unit_revisions_unit ON unit_revisions(unit_id, created_at);
CREATE INDEX IF NOT EXISTS idx_summaries_scope_kind ON summaries(scope_id, kind);
CREATE INDEX IF NOT EXISTS idx_glossary_source ON glossary_terms(source_term);
CREATE INDEX IF NOT EXISTS idx_embeddings_lookup ON embeddings(entity_type, entity_id, model);
"""

_MIGRATION_V1_FTS = (
    """
CREATE VIRTUAL TABLE IF NOT EXISTS units_fts_word USING fts5(
    source_text,
    target_text,
    notes,
    content='units',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS units_fts_trigram USING fts5(
    source_text,
    target_text,
    notes,
    content='units',
    content_rowid='rowid',
    tokenize='trigram'
);

CREATE VIRTUAL TABLE IF NOT EXISTS glossary_fts_word USING fts5(
    source_term,
    aliases_text,
    target_term,
    usage_notes,
    content='glossary_terms',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS glossary_fts_trigram USING fts5(
    source_term,
    aliases_text,
    target_term,
    usage_notes,
    content='glossary_terms',
    content_rowid='rowid',
    tokenize='trigram'
);

CREATE VIRTUAL TABLE IF NOT EXISTS summaries_fts_word USING fts5(
    title,
    content,
    content='summaries',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS summaries_fts_trigram USING fts5(
    title,
    content,
    content='summaries',
    content_rowid='rowid',
    tokenize='trigram'
);
"""
    + _fts_sync_triggers("units", "units_fts_word", ["source_text", "target_text", "notes"])
    + _fts_sync_triggers("units", "units_fts_trigram", ["source_text", "target_text", "notes"])
    + _fts_sync_triggers(
        "glossary_terms",
        "glossary_fts_word",
        ["source_term", "aliases_text", "target_term", "usage_notes"],
    )
    + _fts_sync_triggers(
        "glossary_terms",
        "glossary_fts_trigram",
        ["source_term", "aliases_text", "target_term", "usage_notes"],
    )
    + _fts_sync_triggers("summaries", "summaries_fts_word", ["title", "content"])
    + _fts_sync_triggers("summaries", "summaries_fts_trigram", ["title", "content"])
)


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Return the highest applied migration version, or 0 if uninitialized."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    ver = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
    return int(ver["v"]) if ver is not None else 0


def migrate(conn: sqlite3.Connection) -> int:
    """Apply all pending database migrations and return the resulting schema version."""
    with transaction(conn):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )
    current = get_schema_version(conn)
    if current < 1:
        now = _utc_now().replace("'", "''")
        script = (
            "BEGIN IMMEDIATE;\n"
            + _MIGRATION_V1_TABLES
            + "\n"
            + _MIGRATION_V1_FTS
            + f"\nINSERT INTO schema_migrations (version, applied_at) VALUES (1, '{now}');\n"
            + "COMMIT;\n"
        )
        try:
            conn.executescript(script)
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        current = 1
    return current
