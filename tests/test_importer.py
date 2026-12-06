"""Tests for the canonical scope/unit import contract, flags, and attributes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sarcinator.config import init_project
from sarcinator.errors import ConflictError, ValidationError
from sarcinator.models import AttrDefinition
from sarcinator.services import (
    get_scope,
    import_bundle,
    import_json_file,
    import_jsonl,
    list_flags,
    list_scopes,
    upsert_scope,
)


def test_canonical_import_flags_attrs_and_hierarchy(tmp_path: Path) -> None:
    ctx = init_project(
        tmp_path,
        source_lang="ja",
        target_lang="en",
        extra_attrs=[
            AttrDefinition(name="pov", target_kind="unit", value_type="string", default="third_person")
        ],
    )
    with ctx.connect() as conn:
        upsert_scope(conn, {"slug": "arc1", "kind": "arc", "title": "Arc 1", "seq": 1})
        res = import_bundle(
            conn,
            {
                "flag_definitions": [
                    {
                        "name": "register",
                        "value_type": "enum",
                        "allowed_values": ["casual", "polite", "archaic"],
                        "category": "style",
                    }
                ],
                "scope": {
                    "slug": "ch01",
                    "parent_slug": "arc1",
                    "title": "Chapter 1",
                    "attributes": {"arc_name": "Prologue"},
                },
                "units": [
                    {
                        "source_text": "「我こそは魔王である」",
                        "attributes": {"speaker": "Demon Lord"},
                        "flags": {
                            "register": {"value": "archaic", "note": "Keep archaic pronouns"},
                            "needs_revisit": True,
                            "ad_hoc_flag": True,
                        },
                    },
                    {
                        "source_text": "静寂が広場を包んだ。",
                        "target_text": "Silence enveloped the plaza.",
                        "flags": ["translated"],
                    },
                ],
            },
        )

        assert res.scopes_created == 1
        assert res.units_inserted == 2
        assert res.flags_applied == 4
        assert res.unit_ids == ["ch01.u0001", "ch01.u0002"]

        ch01 = get_scope(conn, "ch01")
        assert ch01.parent_id == "arc1"
        assert ch01.attributes["arc_name"] == "Prologue"

        u1 = conn.execute("SELECT * FROM units WHERE id = 'ch01.u0001'").fetchone()
        assert u1["status"] == "untranslated"
        assert json.loads(u1["attributes_json"]) == {"pov": "third_person", "speaker": "Demon Lord"}

        u2 = conn.execute("SELECT * FROM units WHERE id = 'ch01.u0002'").fetchone()
        assert u2["status"] == "draft"

        flags = {f.name for f in list_flags(conn)}
        assert {"register", "ad_hoc_flag"}.issubset(flags)


def test_import_flag_validation_and_strict_mode(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="zh", target_lang="en")
    with ctx.connect() as conn:
        with pytest.raises(ValidationError, match="Undefined flag"):
            import_bundle(
                conn,
                {
                    "scope": {"slug": "ch01"},
                    "units": [{"source_text": "你好", "flags": ["unknown_flag"]}],
                },
                auto_define_flags=False,
            )

        with pytest.raises(ValidationError, match="allowed="):
            import_bundle(
                conn,
                {
                    "flag_definitions": [
                        {"name": "tone", "value_type": "enum", "allowed_values": ["light", "dark"]}
                    ],
                    "scope": {"slug": "ch01"},
                    "units": [{"source_text": "你好", "flags": {"tone": "invalid"}}],
                },
            )


def test_import_conflict_modes_and_revisions(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        bundle = {
            "scope": {"slug": "ch01"},
            "units": [
                {"id": "ch01.u0001", "seq": 1, "source_text": "元の文", "target_text": "Draft 1"}
            ],
        }
        import_bundle(conn, bundle)

        with pytest.raises(ConflictError):
            import_bundle(conn, bundle, on_conflict="error")

        skipped = import_bundle(conn, bundle, on_conflict="skip")
        assert skipped.units_skipped == 1

        # Update source without overwriting existing target_text
        updated = import_bundle(
            conn,
            {
                "scope": {"slug": "ch01"},
                "units": [
                    {
                        "id": "ch01.u0001",
                        "seq": 1,
                        "source_text": "修正された文",
                        "target_text": "Should not clobber",
                    }
                ],
            },
            on_conflict="update",
            overwrite_target=False,
        )
        assert updated.units_updated == 1
        row = conn.execute("SELECT * FROM units WHERE id = 'ch01.u0001'").fetchone()
        assert row["source_text"] == "修正された文"
        assert row["target_text"] == "Draft 1"

        revs = conn.execute(
            "SELECT field, old_value, new_value FROM unit_revisions WHERE unit_id = 'ch01.u0001'"
        ).fetchall()
        assert [(r["field"], r["old_value"], r["new_value"]) for r in revs] == [
            ("source_text", "元の文", "修正された文")
        ]


def test_import_jsonl_and_json_file(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ko", target_lang="en")
    jsonl_path = tmp_path / "external_ingest.jsonl"
    jsonl_path.write_text(
        "\n".join(
            [
                json.dumps({"scope_slug": "ep01", "scope_title": "Episode 1", "source_text": "첫 번째 문장입니다."}),
                json.dumps({"scope_slug": "ep01", "source_text": "두 번째 문장입니다.", "flags": ["needs_revisit"]}),
                json.dumps({"scope_slug": "ep02", "source_text": "다음 화 시작."}),
            ]
        ),
        encoding="utf-8",
    )

    with ctx.connect() as conn:
        res = import_json_file(conn, jsonl_path)
        assert res.scopes_created == 2
        assert res.units_inserted == 3
        scopes = [s.slug for s in list_scopes(conn)]
        assert scopes == ["ep01", "ep02"]

        res2 = import_jsonl(
            conn,
            json.dumps({"scope": {"slug": "ep02"}, "units": [{"source_text": "추가 문장."}]}),
            on_conflict="update",
        )
        assert res2.units_inserted == 1
        ep02_units = conn.execute(
            "SELECT id, seq FROM units WHERE scope_id = 'ep02' ORDER BY seq"
        ).fetchall()
        assert [(r["id"], r["seq"]) for r in ep02_units] == [("ep02.u0001", 1), ("ep02.u0002", 2)]
