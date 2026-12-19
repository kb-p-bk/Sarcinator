"""Tests for optional .txt and .md starter helpers feeding the canonical importer."""

from __future__ import annotations

from pathlib import Path

from sarcinator.config import init_project
from sarcinator.ingest import md_file_to_bundles, md_to_bundles, txt_file_to_bundles, txt_to_bundles
from sarcinator.services import import_bundle, list_scopes, search_units


def test_txt_to_bundles_cjk_chunking_and_chapters(tmp_path: Path) -> None:
    raw = (
        "第1章 出発\n"
        "朝日が昇った。旅支度を済ませた少年は、静かに玄関の扉を開けた。冷たい風が頬を撫でる。\n\n"
        "「行くぞ！」\n\n"
        "第2章 森の奥\n"
        "深い霧が立ち込めていた。\n"
    )
    bundles = txt_to_bundles(
        raw,
        scope_slug="vol1",
        chapter_pattern=r"^第\d+章.*$",
        max_chars=25,
        default_flags=["needs_revisit"],
        default_attributes={"batch": 1},
    )
    assert len(bundles) == 2
    assert bundles[0]["scope"]["title"] == "第1章 出発"
    assert bundles[1]["scope"]["title"] == "第2章 森の奥"
    assert len(bundles[0]["units"]) >= 3
    assert all(len(u["source_text"]) <= 25 for u in bundles[0]["units"])

    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    txt_file = tmp_path / "arbitrary_input_name.txt"
    txt_file.write_text("第一段。\n\n第二段。", encoding="utf-8")
    single_bundles = txt_file_to_bundles(txt_file, scope_slug="custom_logical_id", title="Prologue")
    with ctx.connect() as conn:
        res = import_bundle(conn, single_bundles)
        assert res.units_inserted == 2
        assert [s.slug for s in list_scopes(conn)] == ["custom_logical_id"]


def test_md_to_bundles_single_and_split(tmp_path: Path) -> None:
    md_text = (
        "# The Silver Gate\n\n"
        "Paragraph one.\n\n"
        "## Courtyard\n\n"
        "Paragraph two.\n\n"
        "# Chapter Two\n\n"
        "Paragraph three.\n"
    )
    single = md_to_bundles(md_text, scope_slug="ch01", split_headings=False)
    assert len(single) == 1
    assert single[0]["scope"]["title"] == "The Silver Gate"
    assert len(single[0]["units"]) == 5

    split = md_to_bundles(md_text, scope_slug="book", split_headings=True, heading_level=1)
    assert len(split) == 2
    assert [b["scope"]["title"] for b in split] == ["The Silver Gate", "Chapter Two"]

    md_file = tmp_path / "source.md"
    md_file.write_text("# 序章\n\n物語はここから始まる。\n", encoding="utf-8")
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        res = import_bundle(conn, md_file_to_bundles(md_file, scope_slug="prologue"))
        assert res.units_inserted == 1
        hits = search_units(conn, "始まる")
        assert [u.id for u in hits] == ["prologue.u0001"]


def test_unit_sizing_modes_line_whole_and_char_budget() -> None:
    text = "Line one.\nLine two.\n\nLine three.\nLine four."

    line_bundles = txt_to_bundles(text, scope_slug="s1", unit_mode="line")
    assert [u["source_text"] for u in line_bundles[0]["units"]] == [
        "Line one.",
        "Line two.",
        "Line three.",
        "Line four.",
    ]

    whole_bundles = txt_to_bundles(text, scope_slug="s1", unit_mode="whole")
    assert len(whole_bundles[0]["units"]) == 1
    assert "Line one." in whole_bundles[0]["units"][0]["source_text"]
    assert "Line four." in whole_bundles[0]["units"][0]["source_text"]

    packed = txt_to_bundles(
        "A.\n\nB.\n\nC.\n\nShort para.",
        scope_slug="s1",
        unit_mode="char_budget",
        min_chars=8,
        max_chars=15,
    )
    texts = [u["source_text"] for u in packed[0]["units"]]
    assert len(texts) == 2
    assert texts[0] == "A.\n\nB.\n\nC."
    assert texts[1] == "Short para."


def test_unit_pattern_preserves_internal_blank_lines_and_extracts_attrs() -> None:
    cicero_sample = (
        "[58] Intro prose before verse:\n\n"
        "Orator vehemens.\n\n"
        "Closing prose of section 58.\n"
        "[59] Next section with [et] brackets and * * * lacuna."
    )
    bundles = txt_to_bundles(
        cicero_sample,
        scope_slug="brutus",
        title="Brutus",
        unit_pattern=r"^\[(?P<section>\d+)\]",
    )
    units = bundles[0]["units"]
    assert len(units) == 2
    assert units[0]["attributes"] == {"section": "58"}
    assert "Orator vehemens." in units[0]["source_text"]
    assert "Closing prose of section 58." in units[0]["source_text"]
    assert units[1]["attributes"] == {"section": "59"}
    assert units[1]["source_text"].startswith("[59] Next section")


def test_single_newline_paragraph_auto_replace_and_batch(tmp_path: Path) -> None:
    from sarcinator.gateway import WorkbenchGateway

    single_nl_text = "Paragraph one.\nParagraph two.\nParagraph three.\nParagraph four."
    auto_bundles = txt_to_bundles(single_nl_text, scope_slug="ch_single", unit_mode="paragraph")
    assert [u["source_text"] for u in auto_bundles[0]["units"]] == [
        "Paragraph one.",
        "Paragraph two.",
        "Paragraph three.",
        "Paragraph four.",
    ]

    strict_double = txt_to_bundles(
        single_nl_text, scope_slug="ch_single", unit_mode="paragraph", paragraph_break="double"
    )
    assert len(strict_double[0]["units"]) == 1

    gw = WorkbenchGateway(None, role="admin")
    gw.project_init(str(tmp_path), source_lang="en", target_lang="en", workflow="editing")

    ch_dir = tmp_path / "chapters"
    ch_dir.mkdir()
    (ch_dir / "01_intro.txt").write_text("First line.\nSecond line.\nThird line.", encoding="utf-8")
    (ch_dir / "02_body.txt").write_text("Fourth line.\n\nFifth line.", encoding="utf-8")

    # Initial ingest with double-newline produces 1 unit in 01_intro; replace re-ingests cleanly
    first_res = gw.ingest_text(
        "chapters/01_intro.txt", "01_intro", mode="paragraph", paragraph_break="double"
    )
    assert first_res["units_inserted"] == 1

    rep_res = gw.ingest_text(
        "chapters/01_intro.txt",
        "01_intro",
        mode="paragraph",
        paragraph_break="auto",
        on_conflict="replace",
    )
    assert rep_res["units_deleted"] == 1
    assert rep_res["units_inserted"] == 3

    # Multi-file batch ingestion via glob_pattern in per_file and single_scope modes
    batch_res = gw.ingest_batch(
        glob_pattern="chapters/*.txt",
        scope_mode="per_file",
        on_conflict="replace",
    )
    assert batch_res["files_processed"] == 2
    assert batch_res["units_deleted"] == 3
    assert batch_res["units_inserted"] == 5
    u1 = gw.unit_get("01_intro.u0001")
    assert u1["attributes"]["source_file"] == "01_intro.txt"
    assert u1["status"] == "unedited"

    merged_res = gw.ingest_batch(
        paths=["chapters/01_intro.txt", "chapters/02_body.txt"],
        scope_mode="single_scope",
        scope="combined",
    )
    assert merged_res["units_inserted"] == 5
    assert gw.unit_get("combined.u0005")["attributes"]["source_file"] == "02_body.txt"
    gw.ctx.close()


