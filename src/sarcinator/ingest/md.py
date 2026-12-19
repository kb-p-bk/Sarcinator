"""Optional starter adapter converting Markdown (.md) into canonical bundles."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from sarcinator.ingest.common import build_bundle, normalize_newlines, segment_units

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def md_to_bundles(
    text: str,
    *,
    scope_slug: str,
    title: str = "",
    kind: str = "chapter",
    split_headings: bool = False,
    heading_level: int = 1,
    unit_mode: str = "paragraph",
    paragraph_break: str = "auto",
    min_chars: int | None = None,
    max_chars: int | None = None,
    unit_pattern: str | None = None,
    scope_attributes: dict[str, Any] | None = None,
    default_flags: list[str] | dict[str, Any] | None = None,
    default_attributes: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Convert Markdown text into canonical scope/unit import bundles."""
    normalized = normalize_newlines(text)
    lines = normalized.split("\n")

    if not split_headings:
        extracted_title = title
        body_lines: list[str] = []
        skipped_first_h1 = False
        for line in lines:
            m = _ATX_HEADING_RE.match(line)
            if m and not skipped_first_h1 and len(m.group(1)) == 1 and not body_lines:
                if not extracted_title:
                    extracted_title = m.group(2).strip()
                skipped_first_h1 = True
                continue
            body_lines.append(line)

        units = segment_units(
            "\n".join(body_lines),
            unit_mode=unit_mode,
            paragraph_break=paragraph_break,
            min_chars=min_chars,
            max_chars=max_chars,
            unit_pattern=unit_pattern,
        )
        return [
            build_bundle(
                scope_slug=scope_slug,
                unit_texts=units,
                title=extracted_title,
                kind=kind,
                scope_attributes=scope_attributes,
                default_flags=default_flags,
                default_attributes=default_attributes,
            )
        ]

    sections: list[tuple[str, list[str]]] = []
    cur_title = title
    cur_lines: list[str] = []

    for line in lines:
        m = _ATX_HEADING_RE.match(line)
        if m and len(m.group(1)) <= heading_level:
            if cur_lines or cur_title:
                if any(l.strip() for l in cur_lines):
                    sections.append((cur_title, cur_lines))
            cur_title = m.group(2).strip()
            cur_lines = []
        else:
            cur_lines.append(line)

    if any(l.strip() for l in cur_lines) or (not sections and cur_title):
        sections.append((cur_title, cur_lines))

    bundles: list[dict[str, Any]] = []
    for idx, (sec_title, sec_lines) in enumerate(sections, start=1):
        sub_slug = scope_slug if len(sections) == 1 else f"{scope_slug}_{idx:03d}"
        units = segment_units(
            "\n".join(sec_lines),
            unit_mode=unit_mode,
            paragraph_break=paragraph_break,
            min_chars=min_chars,
            max_chars=max_chars,
            unit_pattern=unit_pattern,
        )
        bundles.append(
            build_bundle(
                scope_slug=sub_slug,
                unit_texts=units,
                title=sec_title,
                kind=kind,
                seq=idx,
                scope_attributes=scope_attributes,
                default_flags=default_flags,
                default_attributes=default_attributes,
            )
        )
    return bundles


def md_file_to_bundles(
    path: Path | str,
    *,
    scope_slug: str,
    encoding: str = "utf-8",
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Read a .md file and produce canonical import bundles."""
    text = Path(path).read_text(encoding=encoding)
    return md_to_bundles(text, scope_slug=scope_slug, **kwargs)
