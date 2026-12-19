"""SQLAlchemy Core table definitions for Sarcinator."""

from __future__ import annotations

from sqlalchemy import (
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData()

schema_migrations = Table(
    "schema_migrations",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("applied_at", Text, nullable=False),
)

project_meta = Table(
    "project_meta",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value_json", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

scopes = Table(
    "scopes",
    metadata,
    Column("id", Text, primary_key=True),
    Column("slug", Text, nullable=False, unique=True),
    Column("parent_id", Text, ForeignKey("scopes.id", ondelete="SET NULL"), nullable=True),
    Column("kind", Text, nullable=False, server_default="chapter"),
    Column("title", Text, nullable=False, server_default=""),
    Column("seq", Integer, nullable=False, server_default="0"),
    Column("attributes_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Index("idx_scopes_seq", "seq"),
)

units = Table(
    "units",
    metadata,
    Column("id", Text, primary_key=True),
    Column("scope_id", Text, ForeignKey("scopes.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("source_text", Text, nullable=False),
    Column("target_text", Text, nullable=False, server_default=""),
    Column("notes", Text, nullable=False, server_default=""),
    Column("analysis_json", Text, nullable=False, server_default="{}"),
    Column("analysis_text", Text, nullable=False, server_default=""),
    Column("status", Text, nullable=False, server_default="untranslated"),
    Column("attributes_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    UniqueConstraint("scope_id", "seq", name="uq_units_scope_seq"),
    Index("idx_units_scope_seq", "scope_id", "seq"),
    Index("idx_units_status", "status"),
)

flag_definitions = Table(
    "flag_definitions",
    metadata,
    Column("name", Text, primary_key=True),
    Column("description", Text, nullable=False, server_default=""),
    Column("value_type", Text, nullable=False, server_default="bool"),
    Column("allowed_values_json", Text, nullable=False, server_default="[]"),
    Column("category", Text, nullable=False, server_default="custom"),
    Column("created_at", Text, nullable=False),
)

attr_definitions = Table(
    "attr_definitions",
    metadata,
    Column("name", Text, primary_key=True),
    Column("target_kind", Text, nullable=False, server_default="unit"),
    Column("value_type", Text, nullable=False, server_default="string"),
    Column("description", Text, nullable=False, server_default=""),
    Column("default_json", Text, nullable=True),
    Column("created_at", Text, nullable=False),
)

unit_flags = Table(
    "unit_flags",
    metadata,
    Column("unit_id", Text, ForeignKey("units.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "flag_name",
        Text,
        ForeignKey("flag_definitions.name", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("value_json", Text, nullable=False, server_default="true"),
    Column("note", Text, nullable=False, server_default=""),
    Column("set_by_agent", Text, nullable=False, server_default="user"),
    Column("set_by_role", Text, nullable=False, server_default="admin"),
    Column("updated_at", Text, nullable=False),
    Index("idx_unit_flags_name", "flag_name"),
)

unit_revisions = Table(
    "unit_revisions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("unit_id", Text, ForeignKey("units.id", ondelete="CASCADE"), nullable=False),
    Column("field", Text, nullable=False),
    Column("old_value", Text, nullable=True),
    Column("new_value", Text, nullable=True),
    Column("reason", Text, nullable=False, server_default=""),
    Column("agent_id", Text, nullable=False, server_default="user"),
    Column("role", Text, nullable=False, server_default="admin"),
    Column("created_at", Text, nullable=False),
    Index("idx_unit_revisions_unit", "unit_id", "created_at"),
)

summaries = Table(
    "summaries",
    metadata,
    Column("id", Text, primary_key=True),
    Column("scope_id", Text, ForeignKey("scopes.id", ondelete="CASCADE"), nullable=True),
    Column("start_unit_id", Text, ForeignKey("units.id", ondelete="SET NULL"), nullable=True),
    Column("end_unit_id", Text, ForeignKey("units.id", ondelete="SET NULL"), nullable=True),
    Column("kind", Text, nullable=False, server_default="recap"),
    Column("title", Text, nullable=False, server_default=""),
    Column("content", Text, nullable=False),
    Column("updated_by", Text, nullable=False, server_default="user"),
    Column("updated_role", Text, nullable=False, server_default="admin"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Index("idx_summaries_scope_kind", "scope_id", "kind"),
)

entities = Table(
    "entities",
    metadata,
    Column("id", Text, primary_key=True),
    Column("canonical_name", Text, nullable=False),
    Column("target_name", Text, nullable=False, server_default=""),
    Column("kind", Text, nullable=False, server_default="character"),
    Column("aliases_json", Text, nullable=False, server_default="[]"),
    Column("voice_notes", Text, nullable=False, server_default=""),
    Column("traits_json", Text, nullable=False, server_default="{}"),
    Column(
        "first_seen_unit_id",
        Text,
        ForeignKey("units.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

entity_states = Table(
    "entity_states",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entity_id", Text, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False),
    Column("scope_id", Text, ForeignKey("scopes.id", ondelete="CASCADE"), nullable=True),
    Column("start_unit_id", Text, ForeignKey("units.id", ondelete="SET NULL"), nullable=True),
    Column("end_unit_id", Text, ForeignKey("units.id", ondelete="SET NULL"), nullable=True),
    Column("state_notes", Text, nullable=False, server_default=""),
    Column("traits_json", Text, nullable=False, server_default="{}"),
    Column("updated_at", Text, nullable=False),
)

glossary_terms = Table(
    "glossary_terms",
    metadata,
    Column("id", Text, primary_key=True),
    Column("source_term", Text, nullable=False),
    Column("aliases_json", Text, nullable=False, server_default="[]"),
    Column("aliases_text", Text, nullable=False, server_default=""),
    Column("target_term", Text, nullable=False, server_default=""),
    Column("category", Text, nullable=False, server_default="general"),
    Column("usage_notes", Text, nullable=False, server_default=""),
    Column("case_sensitive", Integer, nullable=False, server_default="0"),
    Column("locked", Integer, nullable=False, server_default="0"),
    Column("scope_id", Text, ForeignKey("scopes.id", ondelete="SET NULL"), nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Index("idx_glossary_source", "source_term"),
)

embeddings = Table(
    "embeddings",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entity_type", Text, nullable=False),
    Column("entity_id", Text, nullable=False),
    Column("chunk_field", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("dims", Integer, nullable=False),
    Column("vector_blob", LargeBinary, nullable=False),
    Column("updated_at", Text, nullable=False),
    UniqueConstraint(
        "entity_type", "entity_id", "chunk_field", "model", name="uq_embeddings_key"
    ),
    Index("idx_embeddings_lookup", "entity_type", "entity_id", "model"),
)
