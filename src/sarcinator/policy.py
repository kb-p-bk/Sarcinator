"""Capability-based role policy engine for Sarcinator."""

from __future__ import annotations

from dataclasses import dataclass

from sarcinator.config import DEFAULT_ROLES
from sarcinator.errors import PermissionDeniedError, ValidationError
from sarcinator.models import ProjectConfig

# Maps each canonical tool/operation name to required permission strings (all must match).
TOOL_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "project.info": (),
    "project.open": ("units:read_source",),
    "project.init": ("ingest:run",),
    "flag.define": ("schema:write",),
    "flag.list": (),
    "attr.define": ("schema:write",),
    "attr.list": (),
    "scope.upsert": ("ingest:run",),
    "scope.list": ("units:read_source",),
    "unit.import": ("ingest:run",),
    "ingest.text": ("ingest:run",),
    "ingest.batch": ("ingest:run",),
    "unit.get": ("units:read_source",),
    "unit.window": ("units:read_source",),
    "unit.next": ("units:read_source",),
    "unit.list": ("units:read_source",),
    "unit.put": ("units:write_draft",),
    "unit.put_batch": ("units:write_draft",),
    "unit.flag": ("units:flag:*",),
    "unit.attr": ("units:attr",),
    "unit.history": ("units:read_source",),
    "unit.recent_revisions": ("units:read_source",),
    "unit.revert": ("units:write_final",),
    "session.resume": ("units:read_source",),
    "summary.put": ("summaries:write",),
    "summary.get": ("summaries:read",),
    "summary.list": ("summaries:read",),
    "summary.delete": ("summaries:write",),
    "entity.put": ("entities:write",),
    "entity.get": ("entities:read",),
    "entity.list": ("entities:read",),
    "entity.state_add": ("entities:write",),
    "entity.state_list": ("entities:read",),
    "term.put": ("glossary:write",),
    "term.put_batch": ("glossary:write",),
    "term.get": ("glossary:read",),
    "term.list": ("glossary:read",),
    "term.lock": ("glossary:lock",),
    "term.scan": ("glossary:read",),
    "search.units": ("units:read_source",),
    "search.glossary": ("glossary:read",),
    "search.summaries": ("summaries:read",),
    "export.run": ("export:run",),
}

# Optional capabilities (e.g. CLI/Python semantic indexing) not registered as default MCP tools.
OPTIONAL_TOOL_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "search.index": ("units:read_source",),
    "search.semantic": ("units:read_source",),
}


def _perm_matches(granted: str, required: str) -> bool:
    """Return True if a granted permission pattern satisfies the required permission."""
    if granted == "*" or granted == required:
        return True
    if granted.endswith(":*"):
        prefix = granted[:-1]
        return required.startswith(prefix)
    return False


@dataclass(frozen=True, slots=True)
class RolePolicy:
    """Evaluates permissions for a single role against project role definitions."""

    role: str
    permissions: tuple[str, ...]

    @classmethod
    def from_config(cls, config: ProjectConfig, role: str = "admin") -> RolePolicy:
        """Resolve a RolePolicy from ProjectConfig (falling back to DEFAULT_ROLES)."""
        clean_role = role.strip() or "admin"
        roles_map = config.roles or DEFAULT_ROLES
        if clean_role not in roles_map:
            if clean_role in DEFAULT_ROLES:
                perms = DEFAULT_ROLES[clean_role]
            else:
                raise ValidationError(
                    f"Unknown role {clean_role!r}; defined roles: {sorted(roles_map.keys())}"
                )
        else:
            perms = roles_map[clean_role]
        return cls(role=clean_role, permissions=tuple(perms))

    @classmethod
    def from_default_roles(cls, role: str = "admin") -> RolePolicy:
        """Resolve a RolePolicy against DEFAULT_ROLES when no project is bound yet."""
        clean_role = role.strip() or "admin"
        if clean_role not in DEFAULT_ROLES:
            raise ValidationError(
                f"Unknown role {clean_role!r}; defined roles: {sorted(DEFAULT_ROLES.keys())}"
            )
        return cls(role=clean_role, permissions=tuple(DEFAULT_ROLES[clean_role]))

    def has_permission(self, required: str) -> bool:
        """Return True if this role has the required capability."""
        return any(_perm_matches(g, required) for g in self.permissions)

    def require_permission(self, required: str) -> None:
        """Raise PermissionDeniedError if the role lacks the required capability."""
        if not self.has_permission(required):
            raise PermissionDeniedError(
                f"Role {self.role!r} lacks required permission {required!r}"
            )

    def can_invoke_tool(self, tool_name: str) -> bool:
        """Return True if this role may invoke tool_name."""
        reqs = TOOL_PERMISSIONS.get(tool_name)
        if reqs is None:
            reqs = OPTIONAL_TOOL_PERMISSIONS.get(tool_name)
        if reqs is None:
            return False
        if tool_name == "unit.flag":
            return self.has_permission("units:flag:*") or any(
                p.startswith("units:flag:") for p in self.permissions
            )
        return all(self.has_permission(r) for r in reqs)

    def require_tool(self, tool_name: str) -> None:
        """Raise PermissionDeniedError if this role cannot invoke tool_name."""
        reqs = TOOL_PERMISSIONS.get(tool_name)
        if reqs is None:
            reqs = OPTIONAL_TOOL_PERMISSIONS.get(tool_name)
        if reqs is None:
            raise ValidationError(f"Unknown tool: {tool_name!r}")
        if tool_name == "unit.flag":
            if self.has_permission("units:flag:*") or any(
                p.startswith("units:flag:") for p in self.permissions
            ):
                return
            raise PermissionDeniedError(
                f"Role {self.role!r} lacks flag permissions ('units:flag:*')"
            )
        for req in reqs:
            self.require_permission(req)

    def can_read_target(self) -> bool:
        """Return True if this role may read translated target_text and notes."""
        return self.has_permission("units:read_target")

    def can_write_final(self) -> bool:
        """Return True if this role may modify locked/finalized units."""
        return self.has_permission("units:write_final")

    def can_lock_glossary(self) -> bool:
        """Return True if this role may lock or modify locked glossary terms."""
        return self.has_permission("glossary:lock")

    def can_set_flag(self, flag_name: str) -> bool:
        """Return True if this role may set/clear a specific flag."""
        if flag_name in ("reviewed", "locked"):
            return self.can_write_final() or f"units:flag:{flag_name}" in self.permissions
        return self.has_permission(f"units:flag:{flag_name}")

    def allowed_tools(self) -> list[str]:
        """Return all tool names exposed to this role."""
        return [name for name in TOOL_PERMISSIONS if self.can_invoke_tool(name)]
