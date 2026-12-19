"""Core domain models for Sarcinator."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class FlagDefinition:
    """Schema definition for a unit flag."""

    name: str
    description: str = ""
    value_type: str = "bool"  # "bool" | "string" | "enum"
    allowed_values: list[str] = field(default_factory=list)
    category: str = "custom"


@dataclass(slots=True)
class AttrDefinition:
    """Schema definition for a custom unit or scope attribute."""

    name: str
    target_kind: str = "unit"  # "unit" | "scope" | "both"
    value_type: str = "string"  # "string" | "int" | "float" | "bool" | "json"
    description: str = ""
    default: Any = None


@dataclass(slots=True)
class Scope:
    """Logical container for ordered units (chapter, arc, scene, etc.)."""

    id: str
    slug: str
    parent_id: str | None = None
    kind: str = "chapter"
    title: str = ""
    seq: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class UnitFlag:
    """A flag attached to a translation unit."""

    flag_name: str
    value: Any = True
    note: str = ""
    set_by_agent: str = "user"
    set_by_role: str = "admin"
    updated_at: str = ""


@dataclass(slots=True)
class Unit:
    """Atomic translation unit."""

    id: str
    scope_id: str
    seq: int
    source_text: str
    target_text: str = ""
    notes: str = ""
    analysis: dict[str, Any] = field(default_factory=dict)
    status: str = "untranslated"
    attributes: dict[str, Any] = field(default_factory=dict)
    flags: dict[str, UnitFlag] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class ImportResult:
    """Summary returned by canonical unit.import operations."""

    scopes_created: int = 0
    scopes_updated: int = 0
    units_inserted: int = 0
    units_updated: int = 0
    units_skipped: int = 0
    units_deleted: int = 0
    flags_defined: int = 0
    attrs_defined: int = 0
    flags_applied: int = 0
    unit_ids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ExportConfig:
    """Settings controlling automatic SQLite -> MD/JSON materialization."""

    mode: str = "on_write"  # "on_write" | "manual"
    formats: list[str] = field(default_factory=lambda: ["md_target", "md_bilingual", "json"])
    output_dir: str = "exports"
    include_notes_in_target: bool = False
    include_flag_notes_in_target: bool = False
    include_flag_notes_in_bilingual: bool = False
    include_analysis_in_target: bool = False
    parallel_dir: str = ""
    target_unit_label_attr: str = ""
    target_summary_kinds: list[str] = field(default_factory=list)
    inline_target_summary_kinds: list[str] = field(default_factory=list)
    target_summary_links: bool = False
    target_section_heading_kinds: list[str] = field(default_factory=list)
    target_section_breaks: bool = False
    target_heading_attr: str = ""
    target_break_flag: str = ""
    target_toc: bool = False
    target_toc_collapsible: bool = False
    target_toc_title: str = "Contents"
    target_combined_file: str = ""


@dataclass(slots=True)
class ProjectConfig:
    """Workspace configuration loaded from sarcinator.toml."""

    source_lang: str
    target_lang: str
    project_name: str = ""
    workflow: str = "translation"
    export: ExportConfig = field(default_factory=ExportConfig)
    roles: dict[str, list[str]] = field(default_factory=dict)
    flags: list[FlagDefinition] = field(default_factory=list)
    attributes: list[AttrDefinition] = field(default_factory=list)
    analysis_fields: list[str] = field(default_factory=list)


@dataclass(slots=True)
class UnitRevision:
    """Single historical change recorded for a unit."""

    id: int
    unit_id: str
    field: str
    old_value: str | None
    new_value: str | None
    reason: str = ""
    agent_id: str = "user"
    role: str = "admin"
    created_at: str = ""


@dataclass(slots=True)
class UnitWindow:
    """Sliding context window centered on a unit."""

    center: Unit
    before: list[Unit] = field(default_factory=list)
    after: list[Unit] = field(default_factory=list)


@dataclass(slots=True)
class Summary:
    """Scoped narrative recap, look-ahead note, or style guide."""

    id: str
    kind: str
    content: str
    title: str = ""
    scope_id: str | None = None
    start_unit_id: str | None = None
    end_unit_id: str | None = None
    updated_by: str = "user"
    updated_role: str = "admin"
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class Entity:
    """Character, location, faction, or worldbuilding card."""

    id: str
    canonical_name: str
    target_name: str = ""
    kind: str = "character"
    aliases: list[str] = field(default_factory=list)
    voice_notes: str = ""
    traits: dict[str, Any] = field(default_factory=dict)
    first_seen_unit_id: str | None = None
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class EntityState:
    """Time- or scope-bounded state update for an entity."""

    id: int
    entity_id: str
    scope_id: str | None = None
    start_unit_id: str | None = None
    end_unit_id: str | None = None
    state_notes: str = ""
    traits: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""


@dataclass(slots=True)
class GlossaryTerm:
    """Canonical termbase entry."""

    id: str
    source_term: str
    target_term: str = ""
    aliases: list[str] = field(default_factory=list)
    category: str = "general"
    usage_notes: str = ""
    case_sensitive: bool = False
    locked: bool = False
    scope_id: str | None = None
    created_at: str = ""
    updated_at: str = ""

