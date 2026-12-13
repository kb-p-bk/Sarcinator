"""Markdown renderers for target reading copies, bilingual views, glossary, and summaries."""

from __future__ import annotations

from sarcinator.models import Entity, EntityState, GlossaryTerm, Scope, Summary, Unit


def _collect_flag_note_lines(u: Unit) -> list[str]:
    out: list[str] = []
    for k, v in sorted(u.flags.items()):
        note_text = v.note.strip()
        if note_text:
            collapsed = " ".join(line.strip() for line in note_text.splitlines() if line.strip())
            out.append(f"- **{k}:** {collapsed}")
    return out


def _format_inline_summary(summary: Summary) -> str:
    body = summary.content.strip()
    stripped = body.lstrip()
    if stripped.startswith("# "):
        return "## " + stripped[2:]
    if stripped.startswith("## "):
        return body
    heading = summary.title.strip() or summary.kind.replace("_", " ").title()
    return f"## {heading}\n\n{body}"


def render_scope_target_md(
    scope: Scope,
    units: list[Unit],
    *,
    include_notes: bool = False,
    include_flag_notes: bool = False,
    unit_label_attr: str = "",
    companion_links: list[tuple[str, str]] | None = None,
    inline_summaries: list[Summary] | None = None,
    section_headings: dict[str, list[tuple[int, str]]] | None = None,
    section_breaks: bool = False,
    heading_attr: str = "",
    break_flag: str = "",
) -> str:
    """Render target-language reading Markdown for a scope, including optional headings, breaks, links, summaries, labels, and notes."""
    heading = scope.title or scope.slug
    lines: list[str] = [f"# {heading}", ""]
    if companion_links:
        for label, filename in companion_links:
            lines.append(f"- [{label}](./{filename})")
        lines.append("")
    if inline_summaries:
        for s in inline_summaries:
            lines.append(_format_inline_summary(s))
            lines.append("")
        if units:
            lines.append("---")
            lines.append("")
    prev_heading_attr_val: str | None = None
    for idx, u in enumerate(units):
        u_headings = [
            (lvl, title.strip())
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
        if idx > 0 and (has_flag_break or has_section_break):
            lines.append("---")
            lines.append("")
        for level, title in u_headings:
            lines.append(f"{'#' * level} {title}")
            lines.append("")
        if attr_heading:
            lines.append(f"## {attr_heading}")
            lines.append("")
        body = u.target_text.strip() if u.target_text.strip() else f"_[Untranslated: {u.id}]_"
        if unit_label_attr and unit_label_attr in u.attributes:
            label = str(u.attributes[unit_label_attr]).strip()
            if label and not body.startswith(f"[{label}]"):
                lines.append(f"### [{label}]")
                lines.append("")
        lines.append(body)
        note_lines: list[str] = []
        if include_notes and u.notes.strip():
            note_lines.extend(u.notes.strip().splitlines())
        if include_flag_notes:
            flag_lines = _collect_flag_note_lines(u)
            if flag_lines:
                if note_lines:
                    note_lines.append("")
                note_lines.extend(flag_lines)
        if note_lines:
            lines.append("")
            for note_line in note_lines:
                lines.append(f"> {note_line}" if note_line.strip() else ">")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_scope_bilingual_md(
    scope: Scope, units: list[Unit], *, include_flag_notes: bool = False
) -> str:
    """Render aligned bilingual Markdown including status, flags, attributes, and notes."""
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
        lines.append("**Target:**")
        lines.append(u.target_text if u.target_text.strip() else "_(empty)_")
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
