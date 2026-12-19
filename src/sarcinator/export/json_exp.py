"""Structured JSON serializers for Sarcinator exports."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from sarcinator.models import (
    AttrDefinition,
    Entity,
    EntityState,
    FlagDefinition,
    GlossaryTerm,
    ProjectConfig,
    Scope,
    Summary,
    Unit,
)


def to_json_text(payload: Any) -> str:
    """Serialize payload as formatted UTF-8 JSON."""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def serialize_scope_bundle(scope: Scope, units: list[Unit]) -> dict[str, Any]:
    """Serialize a scope and its hydrated units into a structured JSON dict."""
    return {
        "scope": asdict(scope),
        "units": [
            {
                "id": u.id,
                "scope_id": u.scope_id,
                "seq": u.seq,
                "source_text": u.source_text,
                "target_text": u.target_text,
                "notes": u.notes,
                "analysis": u.analysis,
                "status": u.status,
                "attributes": u.attributes,
                "flags": {k: asdict(v) for k, v in u.flags.items()},
                "created_at": u.created_at,
                "updated_at": u.updated_at,
            }
            for u in units
        ],
    }


def serialize_glossary(terms: list[GlossaryTerm]) -> dict[str, Any]:
    """Serialize all glossary terms into JSON."""
    return {"terms": [asdict(t) for t in terms]}


def serialize_memory(
    summaries: list[Summary],
    entities: list[Entity],
    states_by_entity: dict[str, list[EntityState]],
) -> dict[str, Any]:
    """Serialize summaries and entities (with states) into JSON."""
    return {
        "summaries": [asdict(s) for s in summaries],
        "entities": [
            {
                **asdict(e),
                "states": [asdict(st) for st in states_by_entity.get(e.id, [])],
            }
            for e in entities
        ],
    }


def serialize_project_meta(
    config: ProjectConfig,
    flags: list[FlagDefinition],
    attrs: list[AttrDefinition],
    scopes: list[Scope],
) -> dict[str, Any]:
    """Serialize project metadata, schemas, and scope index into JSON."""
    return {
        "project": {
            "name": config.project_name,
            "source_lang": config.source_lang,
            "target_lang": config.target_lang,
            "workflow": config.workflow,
            "analysis_fields": list(config.analysis_fields),
            "export": asdict(config.export),
        },
        "flag_definitions": [asdict(f) for f in flags],
        "attr_definitions": [asdict(a) for a in attrs],
        "scopes": [asdict(s) for s in scopes],
    }
