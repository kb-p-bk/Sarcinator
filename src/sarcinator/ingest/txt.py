"""Optional starter adapter converting plain .txt input into canonical bundles."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from sarcinator.ingest.common import build_bundle, normalize_newlines, segment_units


def txt_to_bundles(
    text: str,
    *,
    scope_slug: str,
    title: str = "",
    kind: str = "chapter",
    unit_mode: str = "paragraph",
    paragraph_break: str = "auto",
    min_chars: int | None = None,
    max_chars: int | None = None,
    unit_pattern: str | None = None,
    chapter_pattern: str | None = None,
    scope_attributes: dict[str, Any] | None = None,
    default_flags: list[str] | dict[str, Any] | None = None,
    default_attributes: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Convert plain text into one or more canonical scope/unit import bundles."""
    normalized = normalize_newlines(text)
    matches = (
        list(re.compile(chapter_pattern, flags=re.MULTILINE).finditer(normalized))
        if chapter_pattern
        else []
    )

    if not matches:
        units = segment_units(
            normalized,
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
                title=title,
                kind=kind,
                scope_attributes=scope_attributes,
                default_flags=default_flags,
                default_attributes=default_attributes,
            )
        ]

    sections: list[tuple[str, str]] = []
    if matches[0].start() > 0:
        preamble = normalized[: matches[0].start()].strip()
        if preamble:
            sections.append((title or "Preamble", preamble))

    for i, m in enumerate(matches):
        sec_title = m.group(0).strip()
        body_start = m.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(normalized)
        body = normalized[body_start:body_end].strip()
        sections.append((sec_title, body))

    bundles: list[dict[str, Any]] = []
    for idx, (sec_title, body) in enumerate(sections, start=1):
        sub_slug = scope_slug if len(sections) == 1 else f"{scope_slug}_{idx:03d}"
        units = segment_units(
            body,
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


def txt_file_to_bundles(
    path: Path | str,
    *,
    scope_slug: str,
    encoding: str = "utf-8",
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Read a .txt file and produce canonical import bundles."""
    text = Path(path).read_text(encoding=encoding)
    return txt_to_bundles(text, scope_slug=scope_slug, **kwargs)
