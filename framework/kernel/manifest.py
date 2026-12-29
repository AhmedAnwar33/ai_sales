from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from framework.kernel.errors import AppError

RESERVED_PATHS = frozenset({"new", "static", "auth", "admin", "api", "docs", "health"})
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ViewType = Literal["list", "kanban", "form"]


def _default_views() -> list[ViewType]:
    return ["list", "form"]


class ActionDefinition(BaseModel):
    """Declarative Odoo 18+ action/resource definition mapped to clean /app/<path> URLs."""

    id: str = Field(min_length=1, max_length=64)
    module: str = Field(min_length=1, max_length=64)
    path: str | None = Field(default=None, max_length=64)
    model: str = Field(min_length=1, max_length=64)
    title_key: str = Field(min_length=1, max_length=120)
    views: list[ViewType] = Field(default_factory=_default_views)
    default_view: ViewType = "list"
    permission: str | None = None
    icon: str = "ti-box"

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if cleaned in RESERVED_PATHS or not _SLUG_RE.match(cleaned):
            raise ValueError(f"Invalid or reserved action path: {value!r}")
        return cleaned

    @property
    def resolved_path(self) -> str:
        """Return explicit declarative path or automatic fallback action-<id>."""
        if self.path:
            return self.path
        fallback_slug = re.sub(r"[^a-z0-9]+", "-", self.id.lower()).strip("-")
        return f"action-{fallback_slug}"


class ModuleManifest(BaseModel):
    """Declarative manifest loaded from modules/<name>/module.toml."""

    name: str = Field(min_length=1, max_length=64)
    version: str = "0.1.0"
    depends: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    actions: list[ActionDefinition] = Field(default_factory=list)
    enabled_by_default: bool = True


class ActionRegistry:
    """Central Odoo 18+ URL resolver guaranteeing collision-free /app/<path> routing."""

    def __init__(self, prefix: str = "/app") -> None:
        self.prefix = prefix.rstrip("/")
        self._by_path: dict[str, ActionDefinition] = {}
        self._by_id: dict[str, ActionDefinition] = {}

    def register(self, action: ActionDefinition) -> str:
        slug = action.resolved_path
        if slug in self._by_path:
            raise AppError(
                "routing.duplicate_action_path",
                status_code=409,
                params={"path": slug, "existing": self._by_path[slug].id, "new": action.id},
            )
        if action.id in self._by_id:
            raise AppError(
                "routing.duplicate_action_id",
                status_code=409,
                params={"action_id": action.id},
            )
        self._by_path[slug] = action
        self._by_id[action.id] = action
        return f"{self.prefix}/{slug}"

    def resolve_path(self, slug: str) -> ActionDefinition | None:
        return self._by_path.get(slug.strip("/").lower())

    def url_for(
        self,
        action_id: str,
        *,
        record_id: str | int | None = None,
        create: bool = False,
        query: dict[str, str | int] | None = None,
    ) -> str:
        action = self._by_id.get(action_id)
        if not action:
            raise AppError("routing.action_not_found", status_code=404, params={"action_id": action_id})
        base = f"{self.prefix}/{action.resolved_path}"
        if create:
            base = f"{base}/new"
        elif record_id is not None:
            base = f"{base}/{record_id}"
        if query:
            qs = "&".join(f"{k}={v}" for k, v in query.items() if v not in (None, ""))
            if qs:
                base = f"{base}?{qs}"
        return base

    def list_actions(self) -> list[ActionDefinition]:
        return list(self._by_id.values())
