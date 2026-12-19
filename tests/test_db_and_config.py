"""Tests for project configuration, SQLite schema, migrations, and dual FTS5 triggers."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete, text, update

from sarcinator.config import ProjectContext, init_project
from sarcinator.db import CURRENT_SCHEMA_VERSION, migrate
from sarcinator.db.tables import units
from sarcinator.errors import ProjectAlreadyExistsError, ProjectNotFoundError
from sarcinator.models import AttrDefinition, FlagDefinition
from sarcinator.services import import_bundle, list_attrs, list_flags


def test_init_project_and_discovery(tmp_path: Path) -> None:
    ctx = init_project(
        tmp_path,
        source_lang="ja",
        target_lang="en",
        project_name="My Novel",
        extra_flags=[
            FlagDefinition(
                name="system_window",
                description="LitRPG status panel",
                value_type="bool",
                category="custom",
            )
        ],
        extra_attrs=[
            AttrDefinition(
                name="speaker",
                target_kind="unit",
                value_type="string",
                description="Dialogue speaker",
                default="narrator",
            )
        ],
    )

    assert (tmp_path / "sarcinator.toml").is_file()
    assert (tmp_path / ".sarcinator" / "sarcinator.db").is_file()
    assert (tmp_path / "exports").is_dir()

    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    reopened = ProjectContext.open(nested)
    assert reopened.root == ctx.root
    assert reopened.config.source_lang == "ja"
    assert reopened.config.target_lang == "en"
    assert reopened.config.project_name == "My Novel"

    with reopened.connect() as conn:
        assert migrate(conn) == CURRENT_SCHEMA_VERSION
        flag_names = {f.name for f in list_flags(conn)}
        assert {"translated", "needs_revisit", "system_window"}.issubset(flag_names)
        attr_names = {a.name for a in list_attrs(conn)}
        assert "speaker" in attr_names


def test_init_duplicate_and_missing_project(tmp_path: Path) -> None:
    with pytest.raises(ProjectNotFoundError):
        ProjectContext.open(tmp_path)

    init_project(tmp_path, source_lang="zh", target_lang="en")
    with pytest.raises(ProjectAlreadyExistsError):
        init_project(tmp_path, source_lang="zh", target_lang="en")


def test_dual_fts5_triggers_sync_cjk_and_latin(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        import_bundle(
            conn,
            {
                "scope": {"slug": "ch01", "title": "Chapter 1"},
                "units": [
                    {
                        "id": "ch01.u0001",
                        "source_text": "魔法学院の正門前で足を止めた。",
                        "target_text": "He stopped before the main gate of the Magic Academy.",
                        "notes": "Introduce Magic Academy term",
                    },
                    {
                        "id": "ch01.u0002",
                        "source_text": "「よろしく頼むよ、相棒」",
                        "target_text": '"I\'m counting on you, partner."',
                    },
                ],
            },
        )

        # CJK substring search via trigram (>= 3 chars)
        cjk_hits = conn.execute(
            text(
                """
                SELECT u.id FROM units_fts_trigram f
                JOIN units u ON u.rowid = f.rowid
                WHERE units_fts_trigram MATCH '魔法学院'
                """
            )
        ).mappings().fetchall()
        assert [r["id"] for r in cjk_hits] == ["ch01.u0001"]

        # English word search via unicode61
        en_hits = conn.execute(
            text(
                """
                SELECT u.id FROM units_fts_word f
                JOIN units u ON u.rowid = f.rowid
                WHERE units_fts_word MATCH 'Academy'
                """
            )
        ).mappings().fetchall()
        assert [r["id"] for r in en_hits] == ["ch01.u0001"]

        # Update unit and verify FTS triggers refresh old & new tokens
        conn.execute(
            update(units)
            .where(units.c.id == "ch01.u0001")
            .values(
                source_text="錬金術工房の扉を開けた。",
                target_text="He opened the door of the Alchemy Workshop.",
            )
        )
        conn.commit()

        assert (
            conn.execute(
                text("SELECT rowid FROM units_fts_trigram WHERE units_fts_trigram MATCH '魔法学院'")
            ).fetchall()
            == []
        )
        assert (
            len(
                conn.execute(
                    text("SELECT rowid FROM units_fts_trigram WHERE units_fts_trigram MATCH '錬金術'")
                ).fetchall()
            )
            == 1
        )
        assert (
            len(
                conn.execute(
                    text("SELECT rowid FROM units_fts_word WHERE units_fts_word MATCH 'Alchemy'")
                ).fetchall()
            )
            == 1
        )

        # Delete unit and verify FTS index cleanup
        conn.execute(delete(units).where(units.c.id == "ch01.u0001"))
        conn.commit()
        assert (
            conn.execute(
                text("SELECT rowid FROM units_fts_trigram WHERE units_fts_trigram MATCH '錬金術'")
            ).fetchall()
            == []
        )


def test_v1_to_v2_migration_adds_analysis_and_rebuilds_fts(tmp_path: Path) -> None:
    import sqlite3
    from sarcinator.config.toml_io import dump_config_toml
    from sarcinator.db import get_schema_version
    from sarcinator.models import ExportConfig, ProjectConfig
    from sarcinator.services import put_unit, search_units

    cfg = ProjectConfig(source_lang="en", target_lang="en", project_name="Legacy V1")
    (tmp_path / "sarcinator.toml").write_text(dump_config_toml(cfg), encoding="utf-8")
    db_path = tmp_path / ".sarcinator" / "sarcinator.db"
    db_path.parent.mkdir(parents=True)

    # Simulate a legacy v1 SQLite database lacking analysis_json / analysis_text
    raw_conn = sqlite3.connect(db_path)
    raw_conn.executescript(
        """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        CREATE TABLE project_meta (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE scopes (
            id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, parent_id TEXT,
            kind TEXT NOT NULL DEFAULT 'chapter', title TEXT NOT NULL DEFAULT '',
            seq INTEGER NOT NULL DEFAULT 0, attributes_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE units (
            id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, seq INTEGER NOT NULL,
            source_text TEXT NOT NULL, target_text TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'untranslated',
            attributes_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE flag_definitions (
            name TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '', value_type TEXT NOT NULL DEFAULT 'bool',
            allowed_values_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'custom', created_at TEXT NOT NULL
        );
        CREATE TABLE attr_definitions (
            name TEXT PRIMARY KEY, target_kind TEXT NOT NULL DEFAULT 'unit', value_type TEXT NOT NULL DEFAULT 'string',
            description TEXT NOT NULL DEFAULT '', default_json TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE unit_flags (
            unit_id TEXT NOT NULL, flag_name TEXT NOT NULL, value_json TEXT NOT NULL DEFAULT 'true',
            note TEXT NOT NULL DEFAULT '', set_by_agent TEXT NOT NULL DEFAULT 'user',
            set_by_role TEXT NOT NULL DEFAULT 'admin', updated_at TEXT NOT NULL, PRIMARY KEY (unit_id, flag_name)
        );
        CREATE TABLE unit_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, unit_id TEXT NOT NULL, field TEXT NOT NULL,
            old_value TEXT, new_value TEXT, reason TEXT NOT NULL DEFAULT '',
            agent_id TEXT NOT NULL DEFAULT 'user', role TEXT NOT NULL DEFAULT 'admin', created_at TEXT NOT NULL
        );
        CREATE TABLE summaries (
            id TEXT PRIMARY KEY, scope_id TEXT, start_unit_id TEXT, end_unit_id TEXT,
            kind TEXT NOT NULL DEFAULT 'recap', title TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL, updated_by TEXT NOT NULL DEFAULT 'user',
            updated_role TEXT NOT NULL DEFAULT 'admin', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE entities (
            id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL, target_name TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'character', aliases_json TEXT NOT NULL DEFAULT '[]',
            voice_notes TEXT NOT NULL DEFAULT '', traits_json TEXT NOT NULL DEFAULT '{}',
            first_seen_unit_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE entity_states (
            id INTEGER PRIMARY KEY AUTOINCREMENT, entity_id TEXT NOT NULL, scope_id TEXT,
            start_unit_id TEXT, end_unit_id TEXT, state_notes TEXT NOT NULL DEFAULT '',
            traits_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL
        );
        CREATE TABLE glossary_terms (
            id TEXT PRIMARY KEY, source_term TEXT NOT NULL, aliases_json TEXT NOT NULL DEFAULT '[]',
            aliases_text TEXT NOT NULL DEFAULT '', target_term TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT 'general', usage_notes TEXT NOT NULL DEFAULT '',
            case_sensitive INTEGER NOT NULL DEFAULT 0, locked INTEGER NOT NULL DEFAULT 0,
            scope_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE embeddings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            chunk_field TEXT NOT NULL, model TEXT NOT NULL, dims INTEGER NOT NULL,
            vector_blob BLOB NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE units_fts_word USING fts5(source_text, target_text, notes, content='units', content_rowid='rowid', tokenize='unicode61 remove_diacritics 2');
        CREATE VIRTUAL TABLE units_fts_trigram USING fts5(source_text, target_text, notes, content='units', content_rowid='rowid', tokenize='trigram');
        INSERT INTO schema_migrations VALUES (1, '2026-01-01T00:00:00Z');
        INSERT INTO scopes VALUES ('sc1', 'ch01', NULL, 'chapter', 'Chapter 1', 1, '{}', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO units VALUES ('ch01.u0001', 'sc1', 1, 'Legacy builders call slab.', 'Legacy EN', '', 'translated', '{}', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    raw_conn.commit()
    raw_conn.close()

    ctx = ProjectContext.open(tmp_path)
    try:
        with ctx.connect() as conn:
            assert get_schema_version(conn) == 2
            assert [u.id for u in search_units(conn, "builders")] == ["ch01.u0001"]
            put_unit(
                conn,
                "ch01.u0001",
                analysis={"argument": "Augustine picture of language"},
            )
            assert [u.id for u in search_units(conn, "Augustine", fields=["analysis"])] == [
                "ch01.u0001"
            ]
    finally:
        ctx.close()

