"""Tests for CJK glossary scanning, hybrid search, semantic extension, and auto-export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sarcinator.config import ProjectContext, init_project
from sarcinator.errors import PermissionDeniedError, ValidationError
from sarcinator.export import ExportProjector
from sarcinator.gateway import WorkbenchGateway
from sarcinator.services import (
    import_bundle,
    index_embeddings,
    lock_term,
    put_entity,
    put_summary,
    put_term,
    put_unit,
    scan_terms,
    search_glossary,
    search_semantic,
    search_summaries,
    search_units,
)


class _DummyEmbedder:
    """Deterministic bag-of-characters toy embedder for testing the EmbeddingProvider contract."""

    model_name = "dummy-test-v1"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for t in texts:
            v0 = float(sum(1 for ch in t if ch in "魔法魔導"))
            v1 = float(sum(1 for ch in t if ch in "剣刀斬"))
            v2 = float(sum(1 for ch in t if ch in "王城姫"))
            vectors.append([v0 + 0.01, v1 + 0.01, v2 + 0.01])
        return vectors


def test_cjk_longest_match_and_term_locking(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        put_term(conn, source_term="魔法", target_term="magic")
        put_term(conn, source_term="魔法学院", target_term="Magic Academy", aliases=["学院"])
        put_term(conn, source_term="art", target_term="skill")

        lock_term(conn, "魔法学院", locked=True)
        with pytest.raises(PermissionDeniedError):
            put_term(conn, source_term="魔法学院", target_term="Academy of Magic")

        # "魔法" inside "魔法学院" is claimed by longest match; independent "魔法" still matches.
        # "art" must not match inside "start".
        res1 = scan_terms(conn, text="彼は魔法学院に通い、魔法を学ぶ。start")
        matched_sources = {h["term"].source_term: h["count"] for h in res1["terms"]}
        assert matched_sources == {"魔法学院": 1, "魔法": 1}

        res2 = scan_terms(conn, text="魔法学院の門。")
        assert [h["term"].source_term for h in res2["terms"]] == ["魔法学院"]


def test_hybrid_search_cjk_short_tokens_and_isolation(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        import_bundle(
            conn,
            {
                "scope": {"slug": "ch01", "title": "Ch 1"},
                "units": [
                    {
                        "id": "ch01.u0001",
                        "source_text": "炎の剣を抜いた。",
                        "target_text": "He drew the Flame Sword.",
                        "notes": "Artifact sword",
                        "flags": ["translated"],
                    },
                    {
                        "id": "ch01.u0002",
                        "source_text": "魔法陣が青白く光る。",
                        "target_text": "The magic circle glowed pale blue.",
                    },
                ],
            },
        )
        put_term(conn, source_term="炎の剣", target_term="Flame Sword", aliases=["紅蓮の剣"])
        put_summary(conn, kind="recap", title="Battle", content="主人公が炎の剣を手に入れた。")

        # 1-char CJK query ("剣") uses LIKE fallback cleanly
        assert [u.id for u in search_units(conn, "剣")] == ["ch01.u0001"]
        # 3-char CJK query ("魔法陣") uses trigram FTS5
        assert [u.id for u in search_units(conn, "魔法陣")] == ["ch01.u0002"]
        # English word + punctuation safety
        assert [u.id for u in search_units(conn, "Flame")] == ["ch01.u0001"]
        # include_target=False prevents probing target_text or notes
        assert search_units(conn, "Flame", include_target=False) == []

        assert len(search_glossary(conn, "紅蓮の剣")) == 1
        assert len(search_summaries(conn, "炎の剣")) == 1


def test_extensible_semantic_search_interface(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en")
    with ctx.connect() as conn:
        import_bundle(
            conn,
            {
                "scope": {"slug": "ch01"},
                "units": [
                    {"id": "ch01.u0001", "source_text": "魔法と魔導の書"},
                    {"id": "ch01.u0002", "source_text": "鋭い剣で斬る"},
                ],
            },
        )
        with pytest.raises(ValidationError, match="No EmbeddingProvider"):
            search_semantic(conn, "魔法", provider=None)

        provider = _DummyEmbedder()
        count = index_embeddings(conn, provider, entity_type="unit", field="source_text")
        assert count == 2

        hits = search_semantic(conn, "魔導", provider=provider, limit=2)
        assert hits[0]["item"].id == "ch01.u0001"
        assert hits[0]["score"] > hits[1]["score"]


def test_export_projector_incremental_and_zero_units(tmp_path: Path) -> None:
    # Works with 0 units
    ctx = init_project(tmp_path, source_lang="ja", target_lang="en", export_mode="on_write")
    projector = ExportProjector(ctx)
    with ctx.connect() as conn:
        put_term(conn, source_term="勇者", target_term="Hero", locked=True)
        put_summary(conn, kind="style", title="Style Guide", content="Keep dialogue crisp.")
        put_entity(conn, canonical_name="アリス", target_name="Alice")
        written = projector.maybe_auto_export(conn, glossary=True, memory=True, project_meta=True)
        assert (tmp_path / "exports" / "glossary.md").is_file()
        assert (tmp_path / "exports" / "summaries.md").is_file()
        assert (tmp_path / "exports" / "json" / "glossary.json").is_file()
        assert (tmp_path / "exports" / "json" / "project.json").is_file()
        assert len(written) == 5

        # Import scope + translate 1 unit + incremental export
        import_bundle(
            conn,
            {
                "scope": {"slug": "ch01", "title": "Chapter 1: Dawn"},
                "units": [
                    {"source_text": "夜明けだ。", "attributes": {"speaker": "Alice"}},
                    {"source_text": "行こう。"},
                ],
            },
        )
        put_unit(conn, "ch01.u0001", target_text="It is dawn.", set_flags=["translated"])
        scope_files = projector.maybe_auto_export(conn, scope_ids=["ch01"])
        assert len(scope_files) == 3

        target_md = (tmp_path / "exports" / "target" / "ch01.md").read_text(encoding="utf-8")
        assert "# Chapter 1: Dawn" in target_md
        assert "It is dawn." in target_md
        assert "[Untranslated: ch01.u0002]" in target_md

        bilingual_md = (tmp_path / "exports" / "bilingual" / "ch01.md").read_text(encoding="utf-8")
        assert "夜明けだ。" in bilingual_md
        assert "flags: `translated`" in bilingual_md

        scope_json = json.loads(
            (tmp_path / "exports" / "json" / "scopes" / "ch01.json").read_text(encoding="utf-8")
        )
        assert scope_json["scope"]["slug"] == "ch01"
        assert len(scope_json["units"]) == 2
        assert scope_json["units"][0]["flags"]["translated"]["value"] is True

    # Manual mode skips maybe_auto_export
    manual_dir = tmp_path / "manual_proj"
    ctx_manual = init_project(manual_dir, source_lang="ja", target_lang="en", export_mode="manual")
    proj_manual = ExportProjector(ctx_manual)
    with ctx_manual.connect() as conn:
        put_term(conn, source_term="剣", target_term="Sword")
        assert proj_manual.maybe_auto_export(conn, glossary=True) == []
        assert not (manual_dir / "exports" / "glossary.md").exists()
        assert len(proj_manual.export_all(conn)) > 0
        assert (manual_dir / "exports" / "glossary.md").is_file()


def test_latin_word_boundaries_stem_wildcards_and_regex(tmp_path: Path) -> None:
    ctx = init_project(tmp_path, source_lang="la", target_lang="en")
    with ctx.connect() as conn:
        put_term(conn, source_term="res", target_term="matter / state")
        put_term(
            conn,
            source_term="res publica",
            aliases=["re* public*"],
            target_term="the Republic",
        )
        put_term(conn, source_term="consul", aliases=["consul*"], target_term="consul")
        put_term(
            conn,
            source_term="pontifex",
            aliases=[r"re:pontif(?:ex|ic\w*)"],
            target_term="pontiff",
        )
        put_term(conn, source_term="fīlius", target_term="son")
        put_entity(
            conn,
            canonical_name="M. Brutus",
            target_name="Marcus Brutus",
            aliases=["Brut*"],
        )
        put_entity(
            conn,
            canonical_name="Atticus",
            target_name="Atticus",
            aliases=["Attic*"],
        )

        # "res" must NOT match inside praesertim / maiores / mores / oratores;
        # "re* public*" must match inflected "rem publicam" and "rei publicae" and outrank "res".
        passage = (
            "Praesertim cum maiores et oratores mores servent, "
            "consulem et consulibus atque pontificis filius rem publicam "
            "et rei publicae fīlius apud M. Brutum et Atticum defendunt; res est magna."
        )
        scan = scan_terms(conn, text=passage)
        by_source = {h["term"].source_term: h for h in scan["terms"]}
        ent_names = {h["entity"].canonical_name for h in scan["entities"]}

        assert by_source["res"]["count"] == 1
        assert by_source["res publica"]["count"] == 2
        assert set(by_source["res publica"]["matched_forms"]) == {"rem publicam", "rei publicae"}
        assert by_source["consul"]["count"] == 2
        assert by_source["pontifex"]["count"] == 1
        assert by_source["fīlius"]["count"] == 1
        assert ent_names == {"M. Brutus", "Atticus"}


def test_export_target_notes_and_section_labels(tmp_path: Path) -> None:
    ctx = init_project(
        tmp_path,
        source_lang="la",
        target_lang="en",
        include_notes_in_target=True,
        target_unit_label_attr="section",
    )
    proj = ExportProjector(ctx)
    with ctx.connect() as conn:
        import_bundle(
            conn,
            {
                "scope": {"slug": "brutus", "title": "Cicero: Brutus"},
                "units": [
                    {
                        "source_text": "[58] First section.",
                        "target_text": "First translated section.",
                        "notes": "See Ennius fragment.\nKeep 'consul' literal.",
                        "attributes": {"section": "58"},
                    },
                    {
                        "source_text": "[59] Second section.",
                        "target_text": "[59] Already prefixed section.",
                        "notes": "No duplicate label here.",
                        "attributes": {"section": "59"},
                    },
                ],
            },
        )
        proj.export_scope(conn, "brutus")

    target_md = (tmp_path / "exports" / "target" / "brutus.md").read_text(encoding="utf-8")
    assert "### [58]\n\nFirst translated section.\n\n> See Ennius fragment.\n> Keep 'consul' literal." in target_md
    assert "### [59]" not in target_md
    assert "[59] Already prefixed section.\n\n> No duplicate label here." in target_md

    bilingual_md = (tmp_path / "exports" / "bilingual" / "brutus.md").read_text(encoding="utf-8")
    assert "**Notes:**\n\nSee Ennius fragment.\nKeep 'consul' literal." in bilingual_md
    assert "**Notes:** No duplicate label here." in bilingual_md

    # Multi-line / bullet-list notes in bilingual export must begin on a new paragraph
    with ctx.connect() as conn:
        put_unit(
            conn,
            "brutus.u0001",
            notes="- **Cilicia / Rhodes (50 BCE):** Note one.\n- Second bullet.",
        )
        proj.export_scope(conn, "brutus")
    bilingual_md2 = (tmp_path / "exports" / "bilingual" / "brutus.md").read_text(encoding="utf-8")
    assert "**Notes:**\n\n- **Cilicia / Rhodes (50 BCE):** Note one.\n- Second bullet." in bilingual_md2


def test_export_flag_notes_in_target_and_bilingual(tmp_path: Path) -> None:
    ctx = init_project(
        tmp_path,
        source_lang="la",
        target_lang="en",
        include_notes_in_target=True,
        include_flag_notes_in_target=True,
        include_flag_notes_in_bilingual=True,
    )
    proj = ExportProjector(ctx)
    with ctx.connect() as conn:
        import_bundle(
            conn,
            {
                "scope": {"slug": "brutus", "title": "Cicero: Brutus"},
                "units": [
                    {
                        "source_text": "[17] a ddidisset.",
                        "target_text": "Had added.",
                        "notes": "Historical context.",
                        "flags": {"source_typo": {"note": "a ddidisset -> addidisset"}},
                    },
                    {
                        "source_text": "[18] Other text.",
                        "target_text": "Other translation.",
                        "flags": {"textual_crux": {"note": "Corrupt MS reading"}},
                    },
                ],
            },
        )
        proj.export_scope(conn, "brutus")

    target_md = (tmp_path / "exports" / "target" / "brutus.md").read_text(encoding="utf-8")
    assert "> Historical context.\n>\n> - **source_typo:** a ddidisset -> addidisset" in target_md
    assert "Other translation.\n\n> - **textual_crux:** Corrupt MS reading" in target_md

    bilingual_md = (tmp_path / "exports" / "bilingual" / "brutus.md").read_text(encoding="utf-8")
    assert "**Flag Notes:**\n\n- **source_typo:** a ddidisset -> addidisset" in bilingual_md
    assert "**Flag Notes:**\n\n- **textual_crux:** Corrupt MS reading" in bilingual_md

    # Persists through sarcinator.toml reload
    from sarcinator.config import ProjectContext

    reloaded = ProjectContext.open(tmp_path)
    assert reloaded.config.export.include_flag_notes_in_target is True
    assert reloaded.config.export.include_flag_notes_in_bilingual is True


def test_export_hot_reloads_sarcinator_toml_flag_notes_in_live_gateway(tmp_path: Path) -> None:
    from sarcinator.gateway import WorkbenchGateway

    ctx = init_project(
        tmp_path,
        source_lang="la",
        target_lang="en",
        include_notes_in_target=True,
    )
    gw = WorkbenchGateway(ctx, role="admin")
    gw.unit_import(
        {
            "scope": {"slug": "brutus", "title": "Cicero: Brutus"},
            "units": [{"source_text": "[207] adnu merabatur."}],
        }
    )

    # Simulate editing sarcinator.toml mid-session while MCP/gateway is already running
    toml_path = tmp_path / "sarcinator.toml"
    toml_text = toml_path.read_text(encoding="utf-8")
    toml_text = toml_text.replace(
        "include_flag_notes_in_target = false", "include_flag_notes_in_target = true"
    ).replace(
        "include_flag_notes_in_bilingual = false", "include_flag_notes_in_bilingual = true"
    )
    toml_path.write_text(toml_text, encoding="utf-8")

    gw.unit_put_batch(
        [
            {
                "unit_id": "brutus.u0001",
                "target_text": "[207] Was numbered.",
                "set_flags": {
                    "translated": True,
                    "source_typo": {"note": "adnu merabatur -> adnumerabatur"},
                    "textual_crux": {"note": "Editorial insertion <tum et>"},
                },
            }
        ]
    )

    target_md = (tmp_path / "exports" / "target" / "brutus.md").read_text(encoding="utf-8")
    assert "> - **source_typo:** adnu merabatur -> adnumerabatur" in target_md
    assert "> - **textual_crux:** Editorial insertion <tum et>" in target_md

    bilingual_md = (tmp_path / "exports" / "bilingual" / "brutus.md").read_text(encoding="utf-8")
    assert "**Flag Notes:**" in bilingual_md
    assert "- **source_typo:** adnu merabatur -> adnumerabatur" in bilingual_md
    assert "- **textual_crux:** Editorial insertion <tum et>" in bilingual_md

    info = gw.project_info()
    assert info["project"]["export"]["include_flag_notes_in_target"] is True
    assert info["project"]["export"]["include_flag_notes_in_bilingual"] is True


def test_export_sqlite_companion_target_summaries(tmp_path: Path) -> None:
    from sarcinator.config import ProjectContext
    from sarcinator.gateway import WorkbenchGateway

    ctx = init_project(
        tmp_path,
        source_lang="la",
        target_lang="en",
        target_unit_label_attr="section",
        target_summary_kinds=["introduction", "translator_approach"],
    )
    gw = WorkbenchGateway(ctx, role="admin")
    gw.unit_import(
        {
            "scope": {"slug": "brutus", "title": "Cicero: Brutus"},
            "units": [
                {
                    "source_text": "[1] Cum e Cilicia.",
                    "target_text": "When from Cilicia...",
                    "attributes": {"section": "1"},
                }
            ],
        }
    )

    # Store non-translation companion docs in SQLite via summary_put (auto-exported on write)
    gw.summary_put(
        kind="introduction",
        scope="brutus",
        title="Introduction to Brutus",
        content="Composed in 46 BCE.",
    )
    gw.summary_put(
        kind="translator_approach",
        scope="brutus",
        title="Translator Approach",
        content="# Translator Approach\n\nPreserve Roman legal terms.",
    )
    # Regular recap/lookahead summaries stay in summaries.md only, not in exports/target/
    gw.summary_put(kind="recap", scope="brutus", title="Section 1", content="Opening.")

    brutus_md = (tmp_path / "exports" / "target" / "brutus.md").read_text(encoding="utf-8")
    assert brutus_md == "# Cicero: Brutus\n\n### [1]\n\nWhen from Cilicia...\n"

    intro_md = (tmp_path / "exports" / "target" / "introduction.md").read_text(encoding="utf-8")
    assert intro_md == "# Introduction to Brutus\n\nComposed in 46 BCE.\n"

    approach_md = (tmp_path / "exports" / "target" / "translator_approach.md").read_text(
        encoding="utf-8"
    )
    assert approach_md == "# Translator Approach\n\nPreserve Roman legal terms.\n"
    assert not (tmp_path / "exports" / "target" / "recap.md").exists()

    # Bilingual and JSON exports stay 1:1 with translation units
    assert "Composed in 46 BCE." not in (
        tmp_path / "exports" / "bilingual" / "brutus.md"
    ).read_text(encoding="utf-8")
    scope_json = json.loads(
        (tmp_path / "exports" / "json" / "scopes" / "brutus.json").read_text(encoding="utf-8")
    )
    assert len(scope_json["units"]) == 1

    # Also supports multiple entries under one kind with explicit summary_id filenames and TOML hot-reload
    toml_path = tmp_path / "sarcinator.toml"
    toml_text = toml_path.read_text(encoding="utf-8").replace(
        'target_summary_kinds = ["introduction", "translator_approach"]',
        'target_summary_kinds = "frontmatter"',
    )
    toml_path.write_text(toml_text, encoding="utf-8")

    gw.summary_put(
        summary_id="preface",
        kind="frontmatter",
        title="Preface",
        content="Companion preface.",
    )
    preface_md = (tmp_path / "exports" / "target" / "preface.md").read_text(encoding="utf-8")
    assert preface_md == "# Preface\n\nCompanion preface.\n"
    assert gw.project_info()["project"]["export"]["target_summary_kinds"] == ["frontmatter"]
    assert ProjectContext.open(tmp_path).config.export.target_summary_kinds == ["frontmatter"]


def test_export_target_summary_links_and_inline_order(tmp_path: Path) -> None:
    from sarcinator.config import ProjectContext
    from sarcinator.gateway import WorkbenchGateway

    ctx = init_project(
        tmp_path,
        source_lang="la",
        target_lang="en",
        target_unit_label_attr="section",
        target_summary_kinds=["introduction", "translator_approach"],
        target_summary_links=True,
    )
    gw = WorkbenchGateway(ctx, role="admin")
    gw.unit_import(
        {
            "scope": {"slug": "brutus", "title": "Cicero: Brutus"},
            "units": [
                {
                    "source_text": "[1] Cum e Cilicia.",
                    "target_text": "When from Cilicia...",
                    "attributes": {"section": "1"},
                }
            ],
        }
    )
    intro_sum = gw.summary_put(
        kind="introduction",
        scope="brutus",
        title="Introduction to Brutus",
        content="Composed in 46 BCE.",
    )
    gw.summary_put(
        kind="translator_approach",
        scope="brutus",
        title="Translator Approach",
        content="# Translator Approach\n\nPreserve Roman legal terms.",
    )

    # With target_summary_links=True, brutus.md includes nav links without duplicating full text
    linked_md = (tmp_path / "exports" / "target" / "brutus.md").read_text(encoding="utf-8")
    assert "- [Introduction to Brutus](./introduction.md)" in linked_md
    assert "- [Translator Approach](./translator_approach.md)" in linked_md
    assert "Preserve Roman legal terms." not in linked_md

    # Switching inline_target_summary_kinds via sarcinator.toml embeds summaries in configured order
    # and deduplicates links for already-inlined entries on the very next summary_put
    toml_path = tmp_path / "sarcinator.toml"
    toml_text = toml_path.read_text(encoding="utf-8").replace(
        "inline_target_summary_kinds = []",
        'inline_target_summary_kinds = ["translator_approach", "introduction"]',
    )
    toml_path.write_text(toml_text, encoding="utf-8")

    gw.summary_put(
        summary_id=intro_sum["id"],
        kind="introduction",
        scope="brutus",
        title="Introduction to Brutus",
        content="Updated 46 BCE intro.",
    )

    inlined_md = (tmp_path / "exports" / "target" / "brutus.md").read_text(encoding="utf-8")
    assert inlined_md == (
        "# Cicero: Brutus\n\n"
        "## Translator Approach\n\nPreserve Roman legal terms.\n\n"
        "## Introduction to Brutus\n\nUpdated 46 BCE intro.\n\n"
        "---\n\n"
        "### [1]\n\n"
        "When from Cilicia...\n"
    )
    assert "- [Introduction to Brutus]" not in inlined_md
    assert ProjectContext.open(tmp_path).config.export.inline_target_summary_kinds == [
        "translator_approach",
        "introduction",
    ]


def test_target_section_headings_breaks_and_heading_attr(tmp_path: Path) -> None:
    gw = WorkbenchGateway(None, role="admin")
    info = gw.project_init(
        str(tmp_path),
        source_lang="fr",
        target_lang="en",
        project_name="Le Pere Goriot",
        flags=["scene_break:Scene transition break"],
        attributes=["chapter", "section"],
        target_unit_label_attr="section",
        inline_target_summary_kinds=["introduction"],
        target_section_heading_kinds=["chapter", "recap"],
        target_section_breaks=True,
        target_heading_attr="chapter",
        target_break_flag="scene_break",
    )
    exp = info["project"]["export"]
    assert exp["target_section_heading_kinds"] == ["chapter", "recap"]
    assert exp["target_section_breaks"] is True
    assert exp["target_heading_attr"] == "chapter"
    assert exp["target_break_flag"] == "scene_break"

    gw.unit_import(
        {
            "scope": {"slug": "ch01", "title": "A Bourgeois Boarding House", "seq": 1},
            "units": [
                {
                    "seq": 1,
                    "source_text": "Mme Vauquer...",
                    "target_text": "Madame Vauquer keeps a boarding house.",
                    "status": "translated",
                    "attributes": {"chapter": "Part I", "section": "1"},
                },
                {
                    "seq": 2,
                    "source_text": "La salle...",
                    "target_text": "The dining room smells of -rama.",
                    "status": "translated",
                    "attributes": {"chapter": "Part I", "section": "2"},
                    "flags": {"scene_break": True},
                },
                {
                    "seq": 3,
                    "source_text": "Rastignac...",
                    "target_text": "Eugene de Rastignac enters.",
                    "status": "translated",
                    "attributes": {"chapter": "Part I", "section": "3"},
                },
                {
                    "seq": 4,
                    "source_text": "Taillefer...",
                    "target_text": "Taillefer rejects his daughter.",
                    "status": "translated",
                    "attributes": {"chapter": "Part II", "section": "4"},
                    "flags": {"scene_break": True},
                },
            ],
        }
    )
    gw.scope_upsert({"slug": "other", "title": "Other Scope", "seq": 2})

    # Frontmatter summary + anchored chapter/recap headings (plus another scope's summary that must not leak)
    gw.summary_put(
        summary_id="intro",
        kind="introduction",
        scope="ch01",
        title="Translator Note",
        content="Set in 1819 Paris.",
    )
    gw.summary_put(
        kind="chapter",
        scope="ch01",
        title="The Maison Vauquer",
        content="Chapter opening.",
        start_unit_id="ch01.u0001",
    )
    recap1 = gw.summary_put(
        kind="recap",
        scope="ch01",
        title="Scene 1 - Setting the Stage",
        content="Opening description.",
        start_unit_id="ch01.u0001",
    )
    recap3 = gw.summary_put(
        kind="recap",
        scope="ch01",
        title="Scene 3 - Rastignac Arrives",
        content="Young student.",
        start_unit_id="ch01.u0003",
    )
    # Blank title summary should not produce an empty heading
    gw.summary_put(
        kind="recap",
        scope="ch01",
        title="   ",
        content="Untitles notes.",
        start_unit_id="ch01.u0002",
    )
    # Summary scoped to another chapter pointing elsewhere shouldn't show in ch01
    gw.summary_put(
        kind="recap",
        scope="other",
        title="Wrong Scope Heading",
        content="Should stay isolated.",
        start_unit_id="ch01.u0002",
    )

    target_md = (tmp_path / "exports" / "target" / "ch01.md").read_text(encoding="utf-8")
    assert target_md == (
        "# A Bourgeois Boarding House\n\n"
        "## Translator Note\n\nSet in 1819 Paris.\n\n"
        "---\n\n"
        "## The Maison Vauquer\n\n"
        "### Scene 1 - Setting the Stage\n\n"
        "## Part I\n\n"
        "### [1]\n\n"
        "Madame Vauquer keeps a boarding house.\n\n"
        "---\n\n"
        "### [2]\n\n"
        "The dining room smells of -rama.\n\n"
        "---\n\n"
        "### Scene 3 - Rastignac Arrives\n\n"
        "### [3]\n\n"
        "Eugene de Rastignac enters.\n\n"
        "---\n\n"
        "## Part II\n\n"
        "### [4]\n\n"
        "Taillefer rejects his daughter.\n"
    )

    # Bilingual stays pure 1:1 without prose breaks/section headings injected
    bilingual_md = (tmp_path / "exports" / "bilingual" / "ch01.md").read_text(encoding="utf-8")
    assert "### Scene 3 - Rastignac Arrives" not in bilingual_md

    # Deleting recap3 automatically updates exports/target/ch01.md on_write
    gw.summary_delete(recap3["id"])
    updated_md = (tmp_path / "exports" / "target" / "ch01.md").read_text(encoding="utf-8")
    assert "### Scene 3 - Rastignac Arrives" not in updated_md
    assert recap1["title"] in updated_md
    assert "Wrong Scope Heading" not in updated_md

    # Hot-reloading sarcinator.toml with single kind renders ## instead of ### and disables breaks
    toml_path = tmp_path / "sarcinator.toml"
    toml_text = (
        toml_path.read_text(encoding="utf-8")
        .replace('target_section_heading_kinds = ["chapter", "recap"]', 'target_section_heading_kinds = ["recap"]')
        .replace("target_section_breaks = true", "target_section_breaks = false")
        .replace('target_heading_attr = "chapter"', 'target_heading_attr = ""')
        .replace('target_break_flag = "scene_break"', 'target_break_flag = ""')
    )
    toml_path.write_text(toml_text, encoding="utf-8")

    gw.export_run(scope="ch01")
    single_kind_md = (tmp_path / "exports" / "target" / "ch01.md").read_text(encoding="utf-8")
    assert "## Scene 1 - Setting the Stage" in single_kind_md
    assert "### Scene 1 - Setting the Stage" not in single_kind_md
    assert "## Part II" not in single_kind_md
    ctx = ProjectContext.open(tmp_path)
    try:
        assert ctx.config.export.target_section_heading_kinds == ["recap"]
    finally:
        ctx.close()


def test_target_toc_nested_gfm_slugs_and_collapsible(tmp_path: Path) -> None:
    gw = WorkbenchGateway(None, role="admin")
    info = gw.project_init(
        str(tmp_path),
        source_lang="fr",
        target_lang="en",
        project_name="Le Pere Goriot",
        attributes=["part"],
        target_summary_kinds=["introduction"],
        target_summary_links=True,
        target_section_heading_kinds=["chapter", "recap", "beat"],
        target_section_breaks=True,
        target_heading_attr="part",
        target_toc=True,
        target_toc_collapsible=False,
        target_toc_title="Contents",
    )
    exp = info["project"]["export"]
    assert exp["target_toc"] is True
    assert exp["target_toc_collapsible"] is False
    assert exp["target_toc_title"] == "Contents"

    gw.unit_import(
        {
            "scope": {"slug": "goriot", "title": "Le Pere Goriot", "seq": 1},
            "units": [
                {
                    "seq": 1,
                    "source_text": "u1",
                    "target_text": "Opening lines.",
                    "status": "translated",
                    "attributes": {"part": "Paris & Vauquer"},
                },
                {
                    "seq": 2,
                    "source_text": "u2",
                    "target_text": "Dinner talk.",
                    "status": "translated",
                },
                {
                    "seq": 3,
                    "source_text": "u3",
                    "target_text": "Encore!",
                    "status": "translated",
                },
            ],
        }
    )

    # Without any section headings or part attrs, Wait: u1 has part="Paris & Vauquer".
    # Test empty-heading case on a second scope with no headings at all.
    gw.unit_import(
        {
            "scope": {"slug": "plain", "title": "Plain Scope", "seq": 2},
            "units": [{"seq": 1, "source_text": "p1", "target_text": "Just prose.", "status": "translated"}],
        }
    )
    plain_md = (tmp_path / "exports" / "target" / "plain.md").read_text(encoding="utf-8")
    assert "## Contents" not in plain_md
    assert "<details>" not in plain_md

    # Add companion introduction + multi-depth headings including punctuation & duplicate titles
    gw.summary_put(
        summary_id="introduction",
        kind="introduction",
        scope="goriot",
        title="Introduction",
        content="Historical background.",
    )
    gw.summary_put(
        kind="chapter",
        scope="goriot",
        title="Scene 1 — Taillefer's Rejection & the -rama Dinner",
        content="Chapter summary.",
        start_unit_id="goriot.u0001",
    )
    gw.summary_put(
        kind="recap",
        scope="goriot",
        title="The Boarding House",
        content="Recap summary.",
        start_unit_id="goriot.u0001",
    )
    gw.summary_put(
        kind="beat",
        scope="goriot",
        title="Morning Coffee!",
        content="Beat summary.",
        start_unit_id="goriot.u0001",
    )
    # Repeated headings on units 2 & 3 must deduplicate slugs (-1, -2)
    gw.summary_put(
        kind="recap",
        scope="goriot",
        title="The Boarding House",
        content="Second recap with same title.",
        start_unit_id="goriot.u0002",
    )
    gw.summary_put(
        kind="recap",
        scope="goriot",
        title="The Boarding House",
        content="Third recap with same title.",
        start_unit_id="goriot.u0003",
    )

    toc_md = (tmp_path / "exports" / "target" / "goriot.md").read_text(encoding="utf-8")
    assert toc_md == (
        "# Le Pere Goriot\n\n"
        "- [Introduction](./introduction.md)\n\n"
        "## Contents\n\n"
        "- [Scene 1 — Taillefer's Rejection & the -rama Dinner](#scene-1--taillefers-rejection--the--rama-dinner)\n"
        "  - [The Boarding House](#the-boarding-house)\n"
        "    - [Morning Coffee!](#morning-coffee)\n"
        "- [Paris & Vauquer](#paris--vauquer)\n"
        "  - [The Boarding House](#the-boarding-house-1)\n"
        "  - [The Boarding House](#the-boarding-house-2)\n\n"
        "---\n\n"
        "## Scene 1 — Taillefer's Rejection & the -rama Dinner\n\n"
        "### The Boarding House\n\n"
        "#### Morning Coffee!\n\n"
        "## Paris & Vauquer\n\n"
        "Opening lines.\n\n"
        "---\n\n"
        "### The Boarding House\n\n"
        "Dinner talk.\n\n"
        "---\n\n"
        "### The Boarding House\n\n"
        "Encore!\n"
    )

    # Switch to collapsible TOC with custom title via sarcinator.toml hot-reload
    toml_path = tmp_path / "sarcinator.toml"
    toml_text = (
        toml_path.read_text(encoding="utf-8")
        .replace("target_toc_collapsible = false", "target_toc_collapsible = true")
        .replace('target_toc_title = "Contents"', 'target_toc_title = "Scene Index"')
    )
    toml_path.write_text(toml_text, encoding="utf-8")

    gw.export_run(scope="goriot")
    collapsible_md = (tmp_path / "exports" / "target" / "goriot.md").read_text(encoding="utf-8")
    assert (
        "<details>\n"
        "<summary>Scene Index</summary>\n\n"
        "- [Scene 1 — Taillefer's Rejection & the -rama Dinner](#scene-1--taillefers-rejection--the--rama-dinner)\n"
        "  - [The Boarding House](#the-boarding-house)\n"
        "    - [Morning Coffee!](#morning-coffee)\n"
        "- [Paris & Vauquer](#paris--vauquer)\n"
        "  - [The Boarding House](#the-boarding-house-1)\n"
        "  - [The Boarding House](#the-boarding-house-2)\n\n"
        "</details>\n\n"
        "---\n\n"
    ) in collapsible_md
    ctx = ProjectContext.open(tmp_path)
    try:
        assert ctx.config.export.target_toc_collapsible is True
        assert ctx.config.export.target_toc_title == "Scene Index"
    finally:
        ctx.close()


def test_target_combined_file_multi_scope_export_with_toc(tmp_path: Path) -> None:
    gw = WorkbenchGateway(None, role="admin")
    info = gw.project_init(
        str(tmp_path),
        source_lang="en",
        target_lang="en",
        project_name="Year 027-036",
        workflow="editing",
        target_section_heading_kinds=["recap"],
        target_section_breaks=True,
        target_toc=True,
        target_toc_collapsible=True,
        target_toc_title="Contents",
        target_combined_file="chapter.md",
    )
    assert info["project"]["export"]["target_combined_file"] == "chapter.md"

    gw.unit_import(
        [
            {
                "scope": {"slug": "027_045", "title": "Year Header", "seq": 1},
                "units": [
                    {
                        "seq": 1,
                        "source_text": "Year 1819.",
                        "target_text": "Year 1819 (Revised).",
                        "status": "edited",
                    }
                ],
            },
            {
                "scope": {"slug": "028_047", "title": "Section 1", "seq": 2},
                "units": [
                    {
                        "seq": 1,
                        "source_text": "Opening text.",
                        "target_text": "Edited opening text.",
                        "status": "edited",
                    },
                    {
                        "seq": 2,
                        "source_text": "Second beat.",
                        "target_text": "Edited second beat.",
                        "status": "edited",
                    },
                ],
            },
        ]
    )

    gw.summary_put(
        kind="recap",
        scope="028_047",
        title="Key Turning Point",
        content="Section shift.",
        start_unit_id="028_047.u0002",
    )

    combined_path = tmp_path / "exports" / "target" / "chapter.md"
    assert combined_path.is_file()
    combined_md = combined_path.read_text(encoding="utf-8")
    assert combined_md == (
        "# Year 027-036\n\n"
        "<details>\n"
        "<summary>Contents</summary>\n\n"
        "- [Year Header](#year-header)\n"
        "- [Section 1](#section-1)\n"
        "  - [Key Turning Point](#key-turning-point)\n\n"
        "</details>\n\n"
        "---\n\n"
        "## Year Header\n\n"
        "Year 1819 (Revised).\n\n"
        "---\n\n"
        "## Section 1\n\n"
        "Edited opening text.\n\n"
        "---\n\n"
        "### Key Turning Point\n\n"
        "Edited second beat.\n"
    )

    # Individual per-scope target & parallel exports remain intact too
    assert (tmp_path / "exports" / "target" / "027_045.md").is_file()
    assert (tmp_path / "exports" / "target" / "028_047.md").is_file()
    assert (tmp_path / "exports" / "parallel" / "028_047.md").is_file()

    # Live unit edit refreshes exports/target/chapter.md automatically
    gw.unit_put("027_045.u0001", target_text="Year 1819 (Final).")
    refreshed = combined_path.read_text(encoding="utf-8")
    assert "Year 1819 (Final)." in refreshed
    gw.ctx.close()




