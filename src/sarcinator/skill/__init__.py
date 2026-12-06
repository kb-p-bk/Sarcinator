"""Bundled Sarcinator skill guides loaded via importlib.resources."""

from __future__ import annotations

from importlib import resources


def read_skill_markdown() -> str:
    """Return the bundled SKILL.md markdown guide."""
    return (
        resources.files("sarcinator.skill")
        .joinpath("SKILL.md")
        .read_text(encoding="utf-8")
    )


def read_cli_and_tools_markdown() -> str:
    """Return the bundled references/cli_and_tools.md markdown reference."""
    return (
        resources.files("sarcinator.skill")
        .joinpath("references", "cli_and_tools.md")
        .read_text(encoding="utf-8")
    )
