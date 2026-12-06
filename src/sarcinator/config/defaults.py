"""Default workspace constants, role presets, and built-in flag definitions."""

from __future__ import annotations

from sarcinator.models import FlagDefinition

CONFIG_FILENAME = "sarcinator.toml"
STATE_DIRNAME = ".sarcinator"
DB_FILENAME = "sarcinator.db"

DEFAULT_ROLES: dict[str, list[str]] = {
    "admin": ["*"],
    "lookahead": [
        "units:read_source",
        "summaries:read",
        "summaries:write",
        "entities:read",
        "entities:write",
        "glossary:read",
    ],
    "glossary_curator": [
        "units:read_source",
        "units:read_target",
        "glossary:read",
        "glossary:write",
        "entities:read",
        "entities:write",
    ],
    "translator": [
        "units:read_source",
        "units:read_target",
        "units:write_draft",
        "units:flag:*",
        "units:attr",
        "summaries:read",
        "entities:read",
        "glossary:read",
        "glossary:write",
    ],
    "editor": [
        "units:read_source",
        "units:read_target",
        "units:write_draft",
        "units:write_final",
        "units:flag:*",
        "units:attr",
        "summaries:read",
        "summaries:write",
        "entities:read",
        "entities:write",
        "glossary:read",
        "glossary:write",
        "glossary:lock",
        "export:run",
    ],
}

DEFAULT_FLAGS: list[FlagDefinition] = [
    FlagDefinition(
        name="translated",
        description="Unit has a target translation",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="reviewed",
        description="Unit has been reviewed by an editor",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="locked",
        description="Unit is finalized and protected from draft overwrites",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="needs_revisit",
        description="Unit marked for later inspection or revision",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="uncertain_term",
        description="Terminology or proper noun needs verification",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="honorific_check",
        description="Honorifics, pronouns, or speech register need review",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="style_polish",
        description="Prose flow or voice needs polishing",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="continuity_check",
        description="Cross-chapter continuity check requested",
        value_type="bool",
        category="attention",
    ),
    FlagDefinition(
        name="source_typo",
        description="Source text OCR, spacing, or transcription typo noted",
        value_type="bool",
        category="attention",
    ),
]
