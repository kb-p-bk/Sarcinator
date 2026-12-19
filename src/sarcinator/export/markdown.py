"""Markdown renderers for target reading copies, bilingual views, glossary, and summaries."""

from __future__ import annotations

from typing import Any

from sarcinator.models import Entity, EntityState, GlossaryTerm, Scope, Summary, Unit


def _format_analysis_lines(
    analysis: dict[str, Any], ordered_fields: list[str] | None = None
) -> list[str]:
    """Format structured unit analysis facets as readable Markdown bullet lines."""
    if not analysis:
        return []
    ordered_keys: list[str] = []
    for k in ordered_fields or []:
        if k in analysis and k not in ordered_keys:
            ordered_keys.append(k)
    for k in analysis:
        if k not in ordered_keys:
            ordered_keys.append(k)

    out: list[str] = []
    for k in ordered_keys:
        val = analysis[k]
        if isinstance(val, dict):
            out.append(f"- **{k}:**")
            for sub_k, sub_v in val.items():
                out.append(f"  - **{sub_k}:** {sub_v}")
        elif isinstance(val, list):
            if all(not isinstance(item, (dict, list)) for item in val):
                out.append(f"- **{k}:** {', '.join(str(item) for item in val)}")
            else:
                out.append(f"- **{k}:**")
                for item in val:
                    out.append(f"  - {item}")
        else:
            text_val = str(val).strip()
            if "\n" in text_val:
                out.append(f"- **{k}:**")
                for ln in text_val.splitlines():
                    out.append(f"  {ln}" if ln.strip() else "")
            else:
                out.append(f"- **{k}:** {text_val}")
    return out


def _collect_flag_note_lines(u: Unit) -> list[str]:
    out: list[str] = []
    for k, v in sorted(u.flags.items()):
        note_text = v.note.strip()
        if note_text:
            collapsed = " ".join(line.strip() for line in note_text.splitlines() if line.strip())
            out.append(f"- **{k}:** {collapsed}")
    return out


def _format_inline_summary(summary: Summary, *, base_level: int = 2) -> str:
    body = summary.content.strip()
    stripped = body.lstrip()
    prefix = "#" * base_level
    if stripped.startswith("# "):
        return f"{prefix} " + stripped[2:]
    if stripped.startswith("## "):
        return (f"{prefix} " + stripped[3:]) if base_level != 2 else body
    heading = summary.title.strip() or summary.kind.replace("_", " ").title()
    return f"{prefix} {heading}\n\n{body}"


def _slugify_gfm(text: str, seen_counts: dict[str, int], seen_slugs: set[str]) -> str:
    """Generate a GitHub / VS Code heading anchor slug, deduplicating repeats with -1, -2."""
    chars: list[str] = []
    for ch in text.strip().lower():
        if ch.isspace():
            chars.append("-")
        elif ch in ("-", "_") or ch.isalnum():
            chars.append(ch)
    base = "".join(chars) or "section"
    n = seen_counts.get(base, 0)
    slug = base if n == 0 else f"{base}-{n}"
    while slug in seen_slugs:
        n += 1
        slug = f"{base}-{n}"
    seen_counts[base] = n + 1
    seen_slugs.add(slug)
    return slug


def _register_inline_headings(
    rendered_md: str, seen_counts: dict[str, int], seen_slugs: set[str]
) -> None:
    """Track ATX headings inside pre-formatted inline summary Markdown for accurate slug dedup."""
    for raw_line in rendered_md.splitlines():
        s = raw_line.lstrip()
        if not s.startswith("#"):
            continue
        hashes = len(s) - len(s.lstrip("#"))
        if 1 <= hashes <= 6 and len(s) > hashes and s[hashes] == " ":
            title = s[hashes + 1 :].strip().rstrip("#").strip()
            if title:
                _slugify_gfm(title, seen_counts, seen_slugs)


def _format_toc_block(
    entries: list[tuple[int, str, str]], *, collapsible: bool, title: str
) -> list[str]:
    """Render a nested Markdown Table of Contents from (level, title, slug) tuples."""
    toc_lines: list[str] = []
    if collapsible:
        summary_label = title.strip() or "Contents"
        toc_lines.append("<details>")
        toc_lines.append(f"<summary>{summary_label}</summary>")
        toc_lines.append("")
    elif title.strip():
        toc_lines.append(f"## {title.strip()}")
        toc_lines.append("")

    for level, label, slug in entries:
        indent = "  " * max(level - 2, 0)
        escaped = label.replace("[", "\\[").replace("]", "\\]")
        toc_lines.append(f"{indent}- [{escaped}](#{slug})")

    if collapsible:
        toc_lines.append("")
        toc_lines.append("</details>")
    return toc_lines


def _prepare_target_units(
    units: list[Unit],
    *,
    include_analysis: bool,
    placeholder_label: str,
    unit_label_attr: str,
    section_headings: dict[str, list[tuple[int, str]]] | None,
    section_breaks: bool,
    heading_attr: str,
    break_flag: str,
    heading_shift: int = 0,
) -> list[tuple[Unit, list[tuple[int, str]], str, bool, str, str]]:
    prev_heading_attr_val: str | None = None
    prepared: list[tuple[Unit, list[tuple[int, str]], str, bool, str, str]] = []
    for idx, u in enumerate(units):
        u_headings = [
            (min(lvl + heading_shift, 5), title.strip())
            for lvl, title in (section_headings.get(u.id, []) if section_headings else [])
            if title.strip()
        ]
        attr_heading = ""
        if heading_attr and heading_attr in u.attributes:
            raw_val = u.attributes.get(heading_attr)
            if raw_val is not None:
                candidate = str(raw_val).strip()
                if candidate and candidate != prev_heading_attr_val:
                    attr_heading = candidate
                    prev_heading_attr_val = candidate
        has_flag_break = bool(
            break_flag and break_flag in u.flags and bool(u.flags[break_flag].value)
        )
        has_section_break = bool(section_breaks and (u_headings or attr_heading))
        emit_break = idx > 0 and (has_flag_break or has_section_break)
        if u.target_text.strip():
            body = u.target_text.strip()
        elif include_analysis and u.analysis:
            body = ""
        else:
            body = f"_[{placeholder_label}: {u.id}]_"
        unit_label = ""
        if unit_label_attr and unit_label_attr in u.attributes:
            label = str(u.attributes[unit_label_attr]).strip()
            if label and not body.startswith(f"[{label}]"):
                unit_label = label
        prepared.append((u, u_headings, attr_heading, emit_break, unit_label, body))
    return prepared


def _append_unit_block(
    lines: list[str],
    item: tuple[Unit, list[tuple[int, str]], str, bool, str, str],
    *,
    include_notes: bool,
    include_flag_notes: bool,
    include_analysis: bool,
    analysis_fields: list[str] | None,
    attr_heading_level: int = 2,
    unit_label_level: int = 3,
) -> None:
    u, u_headings, attr_heading, emit_break, unit_label, body = item
    if emit_break:
        lines.append("---")
        lines.append("")
    for level, title in u_headings:
        lines.append(f"{'#' * level} {title}")
        lines.append("")
    if attr_heading:
        lines.append(f"{'#' * attr_heading_level} {attr_heading}")
        lines.append("")
    if unit_label:
        lines.append(f"{'#' * unit_label_level} [{unit_label}]")
        lines.append("")
    if body:
        lines.append(body)
    note_lines: list[str] = []
    if include_notes and u.notes.strip():
        note_lines.extend(u.notes.strip().splitlines())
    if include_analysis and u.analysis:
        analysis_lines = _format_analysis_lines(u.analysis, analysis_fields)
        if analysis_lines:
            if note_lines:
                note_lines.append("")
            note_lines.extend(analysis_lines)
    if include_flag_notes:
        flag_lines = _collect_flag_note_lines(u)
        if flag_lines:
            if note_lines:
                note_lines.append("")
            note_lines.extend(flag_lines)
    if note_lines:
        if body:
            lines.append("")
        for note_line in note_lines:
            lines.append(f"> {note_line}" if note_line.strip() else ">")
    lines.append("")


def render_scope_target_md(
    scope: Scope,
    units: list[Unit],
    *,
    include_notes: bool = False,
    include_flag_notes: bool = False,
    include_analysis: bool = False,
    analysis_fields: list[str] | None = None,
    placeholder_label: str = "Untranslated",
    unit_label_attr: str = "",
    companion_links: list[tuple[str, str]] | None = None,
    inline_summaries: list[Summary] | None = None,
    section_headings: dict[str, list[tuple[int, str]]] | None = None,
    section_breaks: bool = False,
    heading_attr: str = "",
    break_flag: str = "",
    toc: bool = False,
    toc_collapsible: bool = False,
    toc_title: str = "Contents",
) -> str:
    """Render target-language reading Markdown for a scope, including optional TOC, headings, breaks, links, summaries, labels, notes, and analysis."""
    heading = scope.title or scope.slug
    prepared_units = _prepare_target_units(
        units,
        include_analysis=include_analysis,
        placeholder_label=placeholder_label,
        unit_label_attr=unit_label_attr,
        section_headings=section_headings,
        section_breaks=section_breaks,
        heading_attr=heading_attr,
        break_flag=break_flag,
    )

    has_toc_headings = any(u_h or attr_h for _, u_h, attr_h, _, _, _ in prepared_units)
    inline_blocks = [_format_inline_summary(s) for s in (inline_summaries or [])]

    toc_entries: list[tuple[int, str, str]] = []
    if toc and has_toc_headings:
        seen_counts: dict[str, int] = {}
        seen_slugs: set[str] = set()
        _slugify_gfm(heading, seen_counts, seen_slugs)
        if not toc_collapsible and toc_title.strip():
            _slugify_gfm(toc_title.strip(), seen_counts, seen_slugs)
        for block in inline_blocks:
            _register_inline_headings(block, seen_counts, seen_slugs)
        for _, u_headings, attr_heading, _, unit_label, _ in prepared_units:
            for level, title in u_headings:
                slug = _slugify_gfm(title, seen_counts, seen_slugs)
                toc_entries.append((level, title, slug))
            if attr_heading:
                slug = _slugify_gfm(attr_heading, seen_counts, seen_slugs)
                toc_entries.append((2, attr_heading, slug))
            if unit_label:
                _slugify_gfm(f"[{unit_label}]", seen_counts, seen_slugs)

    lines: list[str] = [f"# {heading}", ""]
    if companion_links:
        for label, filename in companion_links:
            lines.append(f"- [{label}](./{filename})")
        lines.append("")
    if toc_entries:
        lines.extend(
            _format_toc_block(
                toc_entries, collapsible=toc_collapsible, title=toc_title
            )
        )
        lines.append("")
        if not inline_blocks and units:
            lines.append("---")
            lines.append("")
    if inline_blocks:
        for block in inline_blocks:
            lines.append(block)
            lines.append("")
        if units:
            lines.append("---")
            lines.append("")
    for item in prepared_units:
        _append_unit_block(
            lines,
            item,
            include_notes=include_notes,
            include_flag_notes=include_flag_notes,
            include_analysis=include_analysis,
            analysis_fields=analysis_fields,
        )
    return "\n".join(lines).rstrip() + "\n"


def render_combined_target_md(
    project_title: str,
    sections: list[dict[str, Any]],
    *,
    include_notes: bool = False,
    include_flag_notes: bool = False,
    include_analysis: bool = False,
    analysis_fields: list[str] | None = None,
    placeholder_label: str = "Untranslated",
    unit_label_attr: str = "",
    companion_links: list[tuple[str, str]] | None = None,
    global_inline_summaries: list[Summary] | None = None,
    section_breaks: bool = False,
    heading_attr: str = "",
    break_flag: str = "",
    toc: bool = False,
    toc_collapsible: bool = False,
    toc_title: str = "Contents",
) -> str:
    """Render one combined target-language Markdown document concatenating ordered scopes."""
    doc_heading = project_title.strip() or "Export"
    global_inline_blocks = [_format_inline_summary(s, base_level=2) for s in (global_inline_summaries or [])]

    prepared_sections: list[tuple[str, list[str], list[tuple[Unit, list[tuple[int, str]], str, bool, str, str]]]] = []
    for sec in sections:
        sc: Scope = sec["scope"]
        sec_heading = (sc.title or sc.slug).strip()
        sec_inline_blocks = [
            _format_inline_summary(s, base_level=3)
            for s in (sec.get("inline_summaries") or [])
        ]
        prep = _prepare_target_units(
            sec["units"],
            include_analysis=include_analysis,
            placeholder_label=placeholder_label,
            unit_label_attr=unit_label_attr,
            section_headings=sec.get("section_headings"),
            section_breaks=section_breaks,
            heading_attr=heading_attr,
            break_flag=break_flag,
            heading_shift=1,
        )
        prepared_sections.append((sec_heading, sec_inline_blocks, prep))

    toc_entries: list[tuple[int, str, str]] = []
    if toc and prepared_sections:
        seen_counts: dict[str, int] = {}
        seen_slugs: set[str] = set()
        _slugify_gfm(doc_heading, seen_counts, seen_slugs)
        if not toc_collapsible and toc_title.strip():
            _slugify_gfm(toc_title.strip(), seen_counts, seen_slugs)
        for block in global_inline_blocks:
            _register_inline_headings(block, seen_counts, seen_slugs)
        for sec_heading, sec_inline_blocks, prep in prepared_sections:
            sec_slug = _slugify_gfm(sec_heading, seen_counts, seen_slugs)
            toc_entries.append((2, sec_heading, sec_slug))
            for block in sec_inline_blocks:
                _register_inline_headings(block, seen_counts, seen_slugs)
            for _, u_headings, attr_heading, _, unit_label, _ in prep:
                for level, title in u_headings:
                    slug = _slugify_gfm(title, seen_counts, seen_slugs)
                    toc_entries.append((level, title, slug))
                if attr_heading:
                    slug = _slugify_gfm(attr_heading, seen_counts, seen_slugs)
                    toc_entries.append((3, attr_heading, slug))
                if unit_label:
                    _slugify_gfm(f"[{unit_label}]", seen_counts, seen_slugs)

    lines: list[str] = [f"# {doc_heading}", ""]
    if companion_links:
        for label, filename in companion_links:
            lines.append(f"- [{label}](./{filename})")
        lines.append("")
    if toc_entries:
        lines.extend(
            _format_toc_block(
                toc_entries, collapsible=toc_collapsible, title=toc_title
            )
        )
        lines.append("")
        if not global_inline_blocks and prepared_sections:
            lines.append("---")
            lines.append("")
    if global_inline_blocks:
        for block in global_inline_blocks:
            lines.append(block)
            lines.append("")
        if prepared_sections:
            lines.append("---")
            lines.append("")

    for idx, (sec_heading, sec_inline_blocks, prep) in enumerate(prepared_sections):
        if idx > 0:
            lines.append("---")
            lines.append("")
        lines.append(f"## {sec_heading}")
        lines.append("")
        for block in sec_inline_blocks:
            lines.append(block)
            lines.append("")
        for item in prep:
            _append_unit_block(
                lines,
                item,
                include_notes=include_notes,
                include_flag_notes=include_flag_notes,
                include_analysis=include_analysis,
                analysis_fields=analysis_fields,
                attr_heading_level=3,
                unit_label_level=4,
            )

    return "\n".join(lines).rstrip() + "\n"


def render_scope_bilingual_md(
    scope: Scope,
    units: list[Unit],
    *,
    include_flag_notes: bool = False,
    target_label: str = "Target",
    analysis_fields: list[str] | None = None,
) -> str:
    """Render aligned parallel Markdown including status, flags, attributes, notes, and structured analysis."""
    heading = scope.title or scope.slug
    lines: list[str] = [f"# {heading} (`{scope.slug}`)", ""]
    if scope.attributes:
        attrs_str = ", ".join(f"{k}={v}" for k, v in sorted(scope.attributes.items()))
        lines.append(f"- Scope attributes: {attrs_str}")
        lines.append("")

    for u in units:
        flag_str = ", ".join(
            f"{k}={v.value}" if v.value is not True else k for k, v in sorted(u.flags.items())
        )
        meta_parts = [f"status: `{u.status}`"]
        if flag_str:
            meta_parts.append(f"flags: `{flag_str}`")
        if u.attributes:
            attrs_str = ", ".join(f"{k}={v}" for k, v in sorted(u.attributes.items()))
            meta_parts.append(f"attrs: `{attrs_str}`")

        lines.append(f"## `{u.id}` (#{u.seq})")
        lines.append(f"_{' | '.join(meta_parts)}_")
        lines.append("")
        lines.append("**Source:**")
        lines.append(u.source_text)
        lines.append("")
        lines.append(f"**{target_label}:**")
        lines.append(u.target_text if u.target_text.strip() else "_(empty)_")
        lines.append("")
        if u.analysis:
            analysis_lines = _format_analysis_lines(u.analysis, analysis_fields)
            if analysis_lines:
                lines.append("**Analysis:**")
                lines.append("")
                lines.extend(analysis_lines)
                lines.append("")
        if u.notes.strip():
            note_body = u.notes.strip()
            is_block = "\n" in note_body or note_body.lstrip().startswith(
                ("- ", "* ", "+ ", "> ", "#")
            )
            if is_block:
                lines.append("**Notes:**")
                lines.append("")
                lines.append(note_body)
            else:
                lines.append(f"**Notes:** {note_body}")
            lines.append("")
        if include_flag_notes:
            flag_lines = _collect_flag_note_lines(u)
            if flag_lines:
                lines.append("**Flag Notes:**")
                lines.append("")
                lines.extend(flag_lines)
                lines.append("")
        lines.append("---")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_glossary_md(
    terms: list[GlossaryTerm],
    scopes_by_id: dict[str, Scope],
) -> str:
    """Render the termbase to Markdown."""
    lines: list[str] = ["# Glossary", ""]
    if not terms:
        lines.append("_No glossary terms recorded._")
        return "\n".join(lines) + "\n"

    lines.append("| Source | Target | Aliases | Category | Scope | Locked | Notes |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
    for t in terms:
        aliases = ", ".join(t.aliases)
        scope_label = scopes_by_id[t.scope_id].slug if t.scope_id and t.scope_id in scopes_by_id else "global"
        locked_label = "yes" if t.locked else "no"
        notes = t.usage_notes.replace("\n", " ").replace("|", "\\|")
        src = t.source_term.replace("|", "\\|")
        tgt = t.target_term.replace("|", "\\|")
        lines.append(
            f"| {src} | {tgt} | {aliases} | {t.category} | {scope_label} | {locked_label} | {notes} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_memory_md(
    summaries: list[Summary],
    entities: list[Entity],
    states_by_entity: dict[str, list[EntityState]],
    scopes_by_id: dict[str, Scope],
) -> str:
    """Render summaries and entity cards to Markdown."""
    lines: list[str] = ["# Summaries & Entities", ""]

    lines.append("## Summaries")
    lines.append("")
    if not summaries:
        lines.append("_No summaries recorded._")
        lines.append("")
    else:
        for s in summaries:
            scope_label = (
                scopes_by_id[s.scope_id].slug
                if s.scope_id and s.scope_id in scopes_by_id
                else "global"
            )
            title = s.title or s.id
            lines.append(f"### {title} (`{s.kind}` | scope: `{scope_label}`)")
            if s.start_unit_id or s.end_unit_id:
                lines.append(f"_Range: {s.start_unit_id or '...'} -> {s.end_unit_id or '...'}_")
            lines.append("")
            lines.append(s.content.strip())
            lines.append("")

    lines.append("## Entities")
    lines.append("")
    if not entities:
        lines.append("_No entities recorded._")
        lines.append("")
    else:
        for ent in entities:
            target_part = f" -> **{ent.target_name}**" if ent.target_name else ""
            lines.append(f"### {ent.canonical_name}{target_part} (`{ent.kind}`)")
            if ent.aliases:
                lines.append(f"- Aliases: {', '.join(ent.aliases)}")
            if ent.voice_notes:
                lines.append(f"- Voice: {ent.voice_notes}")
            if ent.traits:
                traits_str = ", ".join(f"{k}={v}" for k, v in sorted(ent.traits.items()))
                lines.append(f"- Traits: {traits_str}")
            states = states_by_entity.get(ent.id, [])
            if states:
                lines.append("- Timeline states:")
                for st in states:
                    st_scope = (
                        scopes_by_id[st.scope_id].slug
                        if st.scope_id and st.scope_id in scopes_by_id
                        else "general"
                    )
                    lines.append(f"  - [{st_scope}] {st.state_notes}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_summary_companion_md(summary: Summary) -> str:
    """Render a SQLite summary entry as a standalone companion Markdown file."""
    body = summary.content.strip()
    if body.lstrip().startswith("# "):
        return body + "\n"
    heading = summary.title.strip() or summary.kind.replace("_", " ").title()
    return f"# {heading}\n\n{body}\n"
