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
