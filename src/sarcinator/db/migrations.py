"""Versioned schema migrations using SQLAlchemy Core + SQLite FTS5 virtual tables."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Connection, func, insert, inspect, select, text

from sarcinator.db.connection import transaction
from sarcinator.db.tables import metadata, schema_migrations

CURRENT_SCHEMA_VERSION = 2


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fts_table_ddls(
    fts_table: str,
    base_table: str,
    columns: list[str],
    tokenizer: str,
) -> list[str]:
    col_list = ", ".join(columns)
    new_vals = ", ".join(f"NEW.{c}" for c in columns)
    old_vals = ", ".join(f"OLD.{c}" for c in columns)
    return [
        (
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {fts_table} USING fts5("
            f"{col_list}, content='{base_table}', content_rowid='rowid', tokenize='{tokenizer}')"
        ),
        (
            f"CREATE TRIGGER IF NOT EXISTS trg_{fts_table}_ai AFTER INSERT ON {base_table} BEGIN "
            f"INSERT INTO {fts_table}(rowid, {col_list}) VALUES (NEW.rowid, {new_vals}); END"
        ),
        (
            f"CREATE TRIGGER IF NOT EXISTS trg_{fts_table}_ad AFTER DELETE ON {base_table} BEGIN "
            f"INSERT INTO {fts_table}({fts_table}, rowid, {col_list}) VALUES ('delete', OLD.rowid, {old_vals}); END"
        ),
        (
            f"CREATE TRIGGER IF NOT EXISTS trg_{fts_table}_au AFTER UPDATE ON {base_table} BEGIN "
            f"INSERT INTO {fts_table}({fts_table}, rowid, {col_list}) VALUES ('delete', OLD.rowid, {old_vals}); "
            f"INSERT INTO {fts_table}(rowid, {col_list}) VALUES (NEW.rowid, {new_vals}); END"
        ),
    ]


_V1_NON_UNIT_FTS_STATEMENTS: list[str] = [
    *_fts_table_ddls(
        "glossary_fts_word",
        "glossary_terms",
        ["source_term", "aliases_text", "target_term", "usage_notes"],
        "unicode61 remove_diacritics 2",
    ),
    *_fts_table_ddls(
        "glossary_fts_trigram",
        "glossary_terms",
        ["source_term", "aliases_text", "target_term", "usage_notes"],
        "trigram",
    ),
    *_fts_table_ddls(
        "summaries_fts_word",
        "summaries",
        ["title", "content"],
        "unicode61 remove_diacritics 2",
    ),
    *_fts_table_ddls(
        "summaries_fts_trigram",
        "summaries",
        ["title", "content"],
        "trigram",
    ),
]

_V2_UNIT_FTS_STATEMENTS: list[str] = [
    *_fts_table_ddls(
        "units_fts_word",
        "units",
        ["source_text", "target_text", "notes", "analysis_text"],
        "unicode61 remove_diacritics 2",
    ),
    *_fts_table_ddls(
        "units_fts_trigram",
        "units",
        ["source_text", "target_text", "notes", "analysis_text"],
        "trigram",
    ),
]


def get_schema_version(conn: Connection) -> int:
    """Return the highest applied migration version, or 0 if uninitialized."""
    if not inspect(conn).has_table("schema_migrations"):
        return 0
    val = conn.execute(
        select(func.coalesce(func.max(schema_migrations.c.version), 0))
    ).scalar_one()
    return int(val)


def migrate(conn: Connection) -> int:
    """Apply all pending database migrations and return the resulting schema version."""
    with transaction(conn):
        metadata.create_all(conn, checkfirst=True)
        current = get_schema_version(conn)
        if current < 1:
            for ddl in _V1_NON_UNIT_FTS_STATEMENTS:
                conn.execute(text(ddl))
            conn.execute(
                insert(schema_migrations).values(version=1, applied_at=_utc_now())
            )
            current = 1
        if current < 2:
            unit_cols = {
                str(r["name"])
                for r in conn.execute(text("PRAGMA table_info(units)")).mappings().fetchall()
            }
            if "analysis_json" not in unit_cols:
                conn.execute(
                    text("ALTER TABLE units ADD COLUMN analysis_json TEXT NOT NULL DEFAULT '{}'")
                )
            if "analysis_text" not in unit_cols:
                conn.execute(
                    text("ALTER TABLE units ADD COLUMN analysis_text TEXT NOT NULL DEFAULT ''")
                )
            for fts_name in ("units_fts_word", "units_fts_trigram"):
                for suffix in ("ai", "ad", "au"):
                    conn.execute(text(f"DROP TRIGGER IF EXISTS trg_{fts_name}_{suffix}"))
                conn.execute(text(f"DROP TABLE IF EXISTS {fts_name}"))
            for ddl in _V2_UNIT_FTS_STATEMENTS:
                conn.execute(text(ddl))
            conn.execute(text("INSERT INTO units_fts_word(units_fts_word) VALUES('rebuild')"))
            conn.execute(
                text("INSERT INTO units_fts_trigram(units_fts_trigram) VALUES('rebuild')")
            )
            conn.execute(
                insert(schema_migrations).values(version=2, applied_at=_utc_now())
            )
            current = 2
        return current
