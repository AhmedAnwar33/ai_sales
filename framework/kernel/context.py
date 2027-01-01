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
    is_sudo: bool = False
    sudo_reason: str = ""

    def has_permission(self, resource: str, action: str) -> bool:
        """Check effective permission strictly inside this actor's context (never escalates silently)."""
        if self.is_superadmin or self.is_sudo or "*:*" in self.permissions:
            return True
        target = f"{resource.strip()}:{action.strip()}"
        wildcard_res = f"{resource.strip()}:*"
        return target in self.permissions or wildcard_res in self.permissions

    def sudo(self, reason: str) -> OrgContext:
        """Return an explicit, auditable elevated context (Odoo-style `sudo()` replacement)."""
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 4:
            raise ValueError("sudo(reason=...) requires an explicit audit reason (min 4 characters).")
        return self.model_copy(
            update={
                "is_sudo": True,
                "sudo_reason": clean_reason[:240],
                "permissions": frozenset({"*:*"}),
            }
        )


class RequestContext(BaseModel):
    """Per-request metadata propagated across services, templates, i18n, and AI agents."""

    request_id: str
    locale: str = "ar"
    direction: str = "rtl"
    org: OrgContext | None = None
