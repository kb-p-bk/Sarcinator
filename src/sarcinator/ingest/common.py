"""Shared segmentation helpers for optional starter text/markdown ingesters."""

from __future__ import annotations

import re
from typing import Any

from sarcinator.errors import ValidationError


def normalize_newlines(text: str) -> str:
    """Normalize CRLF/CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


VALID_PARAGRAPH_BREAKS = ("auto", "double", "single")


def split_paragraphs(text: str, *, paragraph_break: str = "auto") -> list[str]:
    """Split text into non-empty trimmed paragraphs (`auto`, `double`, or `single` newline)."""
    if paragraph_break not in VALID_PARAGRAPH_BREAKS:
        raise ValidationError(
            f"Invalid paragraph_break={paragraph_break!r}; expected one of {VALID_PARAGRAPH_BREAKS}"
        )
    normalized = normalize_newlines(text).strip()
    if not normalized:
        return []
    if paragraph_break == "single":
        return [ln.strip() for ln in normalized.split("\n") if ln.strip()]
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", normalized) if b.strip()]
    if paragraph_break == "auto" and len(blocks) == 1:
        single_lines = [ln.strip() for ln in blocks[0].split("\n") if ln.strip()]
        if len(single_lines) >= 3 or (len(single_lines) >= 2 and len(blocks[0]) > 240):
            return single_lines
    return blocks


def chunk_paragraph(paragraph: str, max_chars: int | None = None) -> list[str]:
    """Split an oversized paragraph along CJK/Latin sentence boundaries."""
    if max_chars is None or max_chars <= 0 or len(paragraph) <= max_chars:
        return [paragraph]

    # Match sentences ending with CJK/Latin punctuation (plus optional closing quotes)
    # or trailing text without terminal punctuation, splitting across newlines.
    sentences = re.findall(
        r"[^\n。！？!?\.]+(?:[。！？!?\.]+[」』\"'”’\)]*)|[^\n]+",
        paragraph,
    )
    parts = [s.strip() for s in sentences if s and s.strip()]
    if not parts:
        return [paragraph]

    chunks: list[str] = []
    buf = ""
    for part in parts:
        if len(part) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(part), max_chars):
                chunks.append(part[i : i + max_chars])
            continue

        candidate = f"{buf}\n{part}" if buf and not _is_cjk_join(buf, part) else f"{buf}{part}"
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            if buf:
                chunks.append(buf)
            buf = part
    if buf:
        chunks.append(buf)
    return chunks


def _is_cjk_join(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return _is_cjk_char(left[-1]) or _is_cjk_char(right[0])


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3040 <= code <= 0x30FF  # Hiragana & Katakana
        or 0x4E00 <= code <= 0x9FFF  # CJK Unified Ideographs
        or 0xAC00 <= code <= 0xD7AF  # Hangul
        or 0x3000 <= code <= 0x303F  # CJK Punctuation
    )


VALID_UNIT_MODES = ("paragraph", "line", "char_budget", "whole")


def segment_units(
    text: str,
    *,
    unit_mode: str = "paragraph",
    paragraph_break: str = "auto",
    min_chars: int | None = None,
    max_chars: int | None = None,
    unit_pattern: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Segment text into (unit_text, extracted_attributes) pairs."""
    if unit_mode not in VALID_UNIT_MODES:
        raise ValidationError(
            f"Invalid unit_mode={unit_mode!r}; expected one of {VALID_UNIT_MODES}"
        )

    normalized = normalize_newlines(text).strip()
    if not normalized:
        return []

    if unit_pattern:
        try:
            pat = re.compile(unit_pattern, flags=re.MULTILINE)
        except re.error as exc:
            raise ValidationError(f"Invalid unit_pattern {unit_pattern!r}: {exc}") from exc
        matches = list(pat.finditer(normalized))
        if matches:
            results: list[tuple[str, dict[str, Any]]] = []
            if matches[0].start() > 0:
                preamble = normalized[: matches[0].start()].strip()
                if preamble:
                    for ch in chunk_paragraph(preamble, max_chars=max_chars):
                        results.append((ch, {}))
            for i, m in enumerate(matches):
                end = matches[i + 1].start() if i + 1 < len(matches) else len(normalized)
                block = normalized[m.start() : end].strip()
                if not block:
                    continue
                attrs = {k: v for k, v in m.groupdict().items() if v is not None}
                for ch in chunk_paragraph(block, max_chars=max_chars):
                    results.append((ch, dict(attrs)))
            return results

    if unit_mode == "whole":
        return [(normalized, {})]

    if unit_mode == "line":
        raw_pieces = [ln.strip() for ln in normalized.split("\n") if ln.strip()]
    else:
        raw_pieces = split_paragraphs(normalized, paragraph_break=paragraph_break)

    pieces: list[str] = []
    for piece in raw_pieces:
        pieces.extend(chunk_paragraph(piece, max_chars=max_chars))

    if unit_mode == "char_budget" or (min_chars is not None and min_chars > 0):
        pieces = _pack_pieces(
            pieces,
            min_chars=min_chars or 0,
            max_chars=max_chars,
            separator="\n" if unit_mode == "line" else "\n\n",
        )
    return [(p, {}) for p in pieces]


def segment_text(
    text: str,
    *,
    unit_mode: str = "paragraph",
    paragraph_break: str = "auto",
    min_chars: int | None = None,
    max_chars: int | None = None,
    unit_pattern: str | None = None,
) -> list[str]:
    """Segment text into units according to unit_mode, paragraph_break, min_chars, max_chars, and unit_pattern."""
    return [
        txt
        for txt, _ in segment_units(
            text,
            unit_mode=unit_mode,
            paragraph_break=paragraph_break,
            min_chars=min_chars,
            max_chars=max_chars,
            unit_pattern=unit_pattern,
        )
    ]


def _pack_pieces(
    pieces: list[str],
    *,
    min_chars: int,
    max_chars: int | None,
    separator: str,
) -> list[str]:
    """Group consecutive pieces to satisfy min_chars without exceeding max_chars."""
    if not pieces:
        return []
    packed: list[str] = []
    buf = ""
    for piece in pieces:
        if not buf:
            buf = piece
            continue
        candidate = f"{buf}{separator}{piece}"
        fits_max = max_chars is None or max_chars <= 0 or len(candidate) <= max_chars
        needs_more = min_chars > 0 and len(buf) < min_chars
        if fits_max and (needs_more or (min_chars == 0 and max_chars is not None and max_chars > 0)):
            buf = candidate
        else:
            packed.append(buf)
            buf = piece
    if buf:
        packed.append(buf)
    return packed


def build_bundle(
    *,
    scope_slug: str,
    unit_texts: list[str | tuple[str, dict[str, Any]]],
    title: str = "",
    kind: str = "chapter",
    seq: int | None = None,
    scope_attributes: dict[str, Any] | None = None,
    default_flags: list[str] | dict[str, Any] | None = None,
    default_attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical import bundle dictionary from segmented unit strings."""
    slug = scope_slug.strip()
    if not slug:
        raise ValidationError("scope_slug must be non-empty")

    scope_obj: dict[str, Any] = {
        "slug": slug,
        "kind": kind,
        "title": title,
        "attributes": dict(scope_attributes or {}),
    }
    if seq is not None:
        scope_obj["seq"] = seq

    units: list[dict[str, Any]] = []
    for idx, item in enumerate(unit_texts, start=1):
        if isinstance(item, tuple):
            src, item_attrs = item
        else:
            src, item_attrs = item, {}
        entry: dict[str, Any] = {
            "seq": idx,
            "source_text": src,
        }
        merged_attrs = {**(default_attributes or {}), **item_attrs}
        if merged_attrs:
            entry["attributes"] = merged_attrs
        if default_flags:
            entry["flags"] = (
                list(default_flags)
                if isinstance(default_flags, list)
                else dict(default_flags)
            )
        units.append(entry)

    return {"scope": scope_obj, "units": units}
