"""Default workspace constants, role presets, and built-in flag definitions."""

from __future__ import annotations

from sarcinator.errors import ValidationError
from sarcinator.models import FlagDefinition

CONFIG_FILENAME = "sarcinator.toml"
STATE_DIRNAME = ".sarcinator"
DB_FILENAME = "sarcinator.db"

VALID_WORKFLOWS = ("translation", "editing", "analysis")
INITIAL_UNIT_STATUSES = ("untranslated", "unedited", "unannotated")
VALID_UNIT_STATUSES = (
    "untranslated",
    "unedited",
    "unannotated",
    "draft",
    "translated",
    "edited",
    "annotated",
    "reviewed",
    "locked",
)

WORKFLOW_PRESETS: dict[str, dict[str, str]] = {
    "translation": {
        "initial_status": "untranslated",
        "done_flag": "translated",
        "placeholder_label": "Untranslated",
        "parallel_dir": "bilingual",
        "target_label": "Target",
    },
    "editing": {
        "initial_status": "unedited",
        "done_flag": "edited",
        "placeholder_label": "Unedited",
        "parallel_dir": "parallel",
        "target_label": "Edited",
    },
    "analysis": {
        "initial_status": "unannotated",
        "done_flag": "annotated",
        "placeholder_label": "Unannotated",
        "parallel_dir": "commentary",
        "target_label": "Commentary",
    },
}


def get_workflow_preset(workflow: str = "translation") -> dict[str, str]:
    """Return status/flag/export naming defaults for the configured project workflow."""
    clean = (workflow or "translation").strip().lower()
    if clean not in WORKFLOW_PRESETS:
        raise ValidationError(
            f"Invalid workflow={workflow!r}; expected one of {VALID_WORKFLOWS}"
        )
    return WORKFLOW_PRESETS[clean]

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
        name="edited",
        description="Unit has an edited target revision",
        value_type="bool",
        category="progress",
    ),
    FlagDefinition(
        name="annotated",
        description="Unit has structured analysis or commentary",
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
