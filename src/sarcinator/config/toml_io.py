"""TOML serialization and deserialization for sarcinator.toml."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from sarcinator.config.defaults import CONFIG_FILENAME, DEFAULT_ROLES, get_workflow_preset
from sarcinator.errors import ProjectNotFoundError
from sarcinator.models import AttrDefinition, ExportConfig, FlagDefinition, ProjectConfig


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def _toml_str_list(raw_val: Any) -> list[str]:
    if isinstance(raw_val, str):
        return [raw_val.strip()] if raw_val.strip() else []
    if isinstance(raw_val, list):
        return [str(k).strip() for k in raw_val if str(k).strip()]
    return []


def _toml_key(key: str) -> str:
    if key.isidentifier() or all(c.isalnum() or c in "-_" for c in key):
        return key
    return _toml_str(key)


def dump_config_toml(config: ProjectConfig) -> str:
    """Serialize a ProjectConfig to TOML."""
    lines: list[str] = [
        "[project]",
        f"name = {_toml_str(config.project_name)}",
        f"source_lang = {_toml_str(config.source_lang)}",
        f"target_lang = {_toml_str(config.target_lang)}",
        f"workflow = {_toml_str(config.workflow)}",
        "",
        "[export]",
        f"mode = {_toml_str(config.export.mode)}",
        f"formats = {_toml_list(config.export.formats)}",
        f"output_dir = {_toml_str(config.export.output_dir)}",
        f"include_notes_in_target = {'true' if config.export.include_notes_in_target else 'false'}",
        f"include_flag_notes_in_target = {'true' if config.export.include_flag_notes_in_target else 'false'}",
        f"include_flag_notes_in_bilingual = {'true' if config.export.include_flag_notes_in_bilingual else 'false'}",
        f"include_analysis_in_target = {'true' if config.export.include_analysis_in_target else 'false'}",
        f"parallel_dir = {_toml_str(config.export.parallel_dir)}",
        f"target_unit_label_attr = {_toml_str(config.export.target_unit_label_attr)}",
        f"target_summary_kinds = {_toml_list(config.export.target_summary_kinds)}",
        f"inline_target_summary_kinds = {_toml_list(config.export.inline_target_summary_kinds)}",
        f"target_summary_links = {'true' if config.export.target_summary_links else 'false'}",
        f"target_section_heading_kinds = {_toml_list(config.export.target_section_heading_kinds)}",
        f"target_section_breaks = {'true' if config.export.target_section_breaks else 'false'}",
        f"target_heading_attr = {_toml_str(config.export.target_heading_attr)}",
        f"target_break_flag = {_toml_str(config.export.target_break_flag)}",
        f"target_toc = {'true' if config.export.target_toc else 'false'}",
        f"target_toc_collapsible = {'true' if config.export.target_toc_collapsible else 'false'}",
        f"target_toc_title = {_toml_str(config.export.target_toc_title)}",
        f"target_combined_file = {_toml_str(config.export.target_combined_file)}",
        "",
        "[analysis]",
        f"fields = {_toml_list(config.analysis_fields)}",
        "",
        "[roles]",
    ]
    for role_name, perms in config.roles.items():
        lines.append(f"{_toml_key(role_name)} = {_toml_list(perms)}")

    for fl in config.flags:
        lines.extend(
            [
                "",
                "[[flags]]",
                f"name = {_toml_str(fl.name)}",
                f"description = {_toml_str(fl.description)}",
                f"value_type = {_toml_str(fl.value_type)}",
                f"category = {_toml_str(fl.category)}",
            ]
        )
        if fl.allowed_values:
            lines.append(f"allowed_values = {_toml_list(fl.allowed_values)}")

    for attr in config.attributes:
        lines.extend(
            [
                "",
                "[[attributes]]",
                f"name = {_toml_str(attr.name)}",
                f"target_kind = {_toml_str(attr.target_kind)}",
                f"value_type = {_toml_str(attr.value_type)}",
                f"description = {_toml_str(attr.description)}",
            ]
        )
        if attr.default is not None:
            lines.append(f"default = {json.dumps(attr.default, ensure_ascii=False)}")

    lines.append("")
    return "\n".join(lines)


def load_config(project_root: Path | str) -> ProjectConfig:
    """Load sarcinator.toml from project_root."""
    root = Path(project_root).resolve()
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        raise ProjectNotFoundError(f"Missing {CONFIG_FILENAME} in {root}")

    with cfg_path.open("rb") as f:
        raw: dict[str, Any] = tomllib.load(f)

    proj = raw.get("project", {})
    exp_raw = raw.get("export", {})
    export_cfg = ExportConfig(
        mode=str(exp_raw.get("mode", "on_write")),
        formats=list(exp_raw.get("formats", ["md_target", "md_bilingual", "json"])),
        output_dir=str(exp_raw.get("output_dir", "exports")),
        include_notes_in_target=bool(exp_raw.get("include_notes_in_target", False)),
        include_flag_notes_in_target=bool(exp_raw.get("include_flag_notes_in_target", False)),
        include_flag_notes_in_bilingual=bool(exp_raw.get("include_flag_notes_in_bilingual", False)),
        include_analysis_in_target=bool(exp_raw.get("include_analysis_in_target", False)),
        parallel_dir=str(exp_raw.get("parallel_dir", "")),
        target_unit_label_attr=str(exp_raw.get("target_unit_label_attr", "")),
        target_summary_kinds=_toml_str_list(exp_raw.get("target_summary_kinds", [])),
        inline_target_summary_kinds=_toml_str_list(exp_raw.get("inline_target_summary_kinds", [])),
        target_summary_links=bool(exp_raw.get("target_summary_links", False)),
        target_section_heading_kinds=_toml_str_list(exp_raw.get("target_section_heading_kinds", [])),
        target_section_breaks=bool(exp_raw.get("target_section_breaks", False)),
        target_heading_attr=str(exp_raw.get("target_heading_attr", "")),
        target_break_flag=str(exp_raw.get("target_break_flag", "")),
        target_toc=bool(exp_raw.get("target_toc", False)),
        target_toc_collapsible=bool(exp_raw.get("target_toc_collapsible", False)),
        target_toc_title=str(exp_raw.get("target_toc_title", "Contents")),
        target_combined_file=str(exp_raw.get("target_combined_file", "")),
    )

    roles_raw = raw.get("roles", {})
    roles = {str(k): [str(p) for p in v] for k, v in roles_raw.items()} or {
        k: list(v) for k, v in DEFAULT_ROLES.items()
    }

    flags = [
        FlagDefinition(
            name=str(item["name"]),
            description=str(item.get("description", "")),
            value_type=str(item.get("value_type", "bool")),
            allowed_values=[str(v) for v in item.get("allowed_values", [])],
            category=str(item.get("category", "custom")),
        )
        for item in raw.get("flags", [])
    ]

    attrs = [
        AttrDefinition(
            name=str(item["name"]),
            target_kind=str(item.get("target_kind", "unit")),
            value_type=str(item.get("value_type", "string")),
            description=str(item.get("description", "")),
            default=item.get("default"),
        )
        for item in raw.get("attributes", [])
    ]

    workflow = str(proj.get("workflow", "translation")).strip().lower() or "translation"
    get_workflow_preset(workflow)
    analysis_raw = raw.get("analysis", {})

    return ProjectConfig(
        source_lang=str(proj.get("source_lang", "")),
        target_lang=str(proj.get("target_lang", "")),
        project_name=str(proj.get("name", "")),
        workflow=workflow,
        export=export_cfg,
        roles=roles,
        flags=flags,
        attributes=attrs,
        analysis_fields=_toml_str_list(analysis_raw.get("fields", [])),
    )
