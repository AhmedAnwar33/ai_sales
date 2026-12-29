from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field


class OrgContext(BaseModel):
    """Authenticated multi-tenant context derived strictly from signed tokens or verified API keys."""

    user_id: UUID
    org_id: UUID
    role: str
    is_superadmin: bool = False
    permissions: frozenset[str] = Field(default_factory=frozenset)


class RequestContext(BaseModel):
    """Per-request metadata propagated across services, templates, i18n, and AI agents."""

    request_id: str
    locale: str = "ar"
    direction: str = "rtl"
    org: OrgContext | None = None
