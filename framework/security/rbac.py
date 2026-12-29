from __future__ import annotations

from uuid import UUID

import casbin
from casbin.model import Model
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from framework.security.models import RolePermission

CUSTOM_USER_MARKER_RESOURCE = "__custom__"
CUSTOM_USER_MARKER_ACTION = "enabled"

_RBAC_DOMAIN_MODEL = """
[request_definition]
r = sub, dom, obj, act

[policy_definition]
p = sub, dom, obj, act

[role_definition]
g = _, _, _

[policy_effect]
e = some(where (p.eft == allow))

[matchers]
m = (r.sub == p.sub || g(r.sub, p.sub, r.dom)) && r.dom == p.dom && (r.obj == p.obj || p.obj == '*') && (r.act == p.act || p.act == '*')
"""

DEFAULT_ROLE_PERMISSIONS: dict[str, list[tuple[str, str]]] = {
    "tenant_admin": [
        ("users", "read"),
        ("users", "write"),
        ("roles", "read"),
        ("roles", "write"),
        ("api_keys", "read"),
        ("api_keys", "write"),
        ("secrets", "read"),
        ("secrets", "write"),
        ("audit", "read"),
        ("agents", "run"),
        ("hitl", "approve"),
        ("automations", "read"),
        ("automations", "write"),
        ("jobs", "read"),
        ("jobs", "write"),
        ("chatter", "read"),
        ("chatter", "write"),
        ("contacts", "read"),
        ("contacts", "write"),
        ("ai_sales", "read"),
        ("ai_sales", "write"),
        ("ai_sales", "handoff"),
        ("odoo", "read"),
        ("odoo", "sync"),
    ],
    "manager": [
        ("users", "read"),
        ("audit", "read"),
        ("agents", "run"),
        ("hitl", "approve"),
        ("automations", "read"),
        ("automations", "write"),
        ("jobs", "read"),
        ("chatter", "read"),
        ("chatter", "write"),
        ("contacts", "read"),
        ("contacts", "write"),
        ("ai_sales", "read"),
        ("ai_sales", "write"),
        ("ai_sales", "handoff"),
        ("odoo", "read"),
    ],
    "member": [
        ("agents", "run"),
        ("automations", "read"),
        ("jobs", "read"),
        ("chatter", "read"),
        ("chatter", "write"),
        ("contacts", "read"),
        ("contacts", "write"),
        ("ai_sales", "read"),
        ("ai_sales", "write"),
    ],
    "viewer": [
        ("chatter", "read"),
        ("contacts", "read"),
        ("ai_sales", "read"),
    ],
}


def user_subject(user_id: UUID | str) -> str:
    return f"user:{user_id}"


def build_enforcer_from_policies(policies: list[tuple[str, str, str, str]]) -> casbin.Enforcer:
    """Create an in-memory PyCasbin domain enforcer loaded with (sub, org_id, resource, action) tuples."""
    model = Model()
    model.load_model_from_text(_RBAC_DOMAIN_MODEL)
    enforcer = casbin.Enforcer(model)
    for role_name, dom, resource, action in policies:
        enforcer.add_policy(role_name, dom, resource, action)
    return enforcer


class CasbinRBACService:
    """Multi-tenant PyCasbin RBAC service supporting both role defaults and Odoo-style per-user module grants."""

    def __init__(self) -> None:
        self._cache: dict[str, casbin.Enforcer] = {}

    def invalidate_org(self, org_id: UUID | str) -> None:
        self._cache.pop(str(org_id), None)

    async def seed_default_permissions(self, session: AsyncSession, org_id: UUID) -> int:
        existing = (
            await session.execute(select(RolePermission.id).where(RolePermission.org_id == org_id).limit(1))
        ).scalar_one_or_none()
        if existing is not None:
            return 0
        count = 0
        for role_name, perms in DEFAULT_ROLE_PERMISSIONS.items():
            for resource, action in perms:
                session.add(
                    RolePermission(
                        org_id=org_id,
                        role_name=role_name,
                        resource=resource,
                        action=action,
                    )
                )
                count += 1
        await session.flush()
        self.invalidate_org(org_id)
        return count

    async def get_enforcer(self, session: AsyncSession, org_id: UUID) -> casbin.Enforcer:
        key = str(org_id)
        if key in self._cache:
            return self._cache[key]
        rows = (
            await session.execute(
                select(RolePermission.role_name, RolePermission.resource, RolePermission.action).where(
                    RolePermission.org_id == org_id
                )
            )
        ).all()
        enforcer = build_enforcer_from_policies([(r[0], key, r[1], r[2]) for r in rows])
        self._cache[key] = enforcer
        return enforcer

    async def is_allowed(
        self,
        session: AsyncSession,
        *,
        org_id: UUID,
        role: str,
        resource: str,
        action: str,
        user_id: UUID | None = None,
        is_superadmin: bool = False,
    ) -> bool:
        if is_superadmin:
            return True
        enforcer = await self.get_enforcer(session, org_id)
        dom = str(org_id)
        if user_id is not None:
            u_sub = user_subject(user_id)
            if enforcer.enforce(u_sub, dom, CUSTOM_USER_MARKER_RESOURCE, CUSTOM_USER_MARKER_ACTION):
                return bool(enforcer.enforce(u_sub, dom, resource, action))
        return bool(enforcer.enforce(role, dom, resource, action))

    async def list_permissions_for_role(self, session: AsyncSession, org_id: UUID, role: str) -> frozenset[str]:
        rows = (
            await session.execute(
                select(RolePermission.resource, RolePermission.action).where(
                    RolePermission.org_id == org_id,
                    RolePermission.role_name == role,
                )
            )
        ).all()
        return frozenset(f"{r[0]}:{r[1]}" for r in rows if r[0] != CUSTOM_USER_MARKER_RESOURCE)

    async def list_effective_permissions(
        self,
        session: AsyncSession,
        *,
        org_id: UUID,
        role: str,
        user_id: UUID | None = None,
    ) -> tuple[frozenset[str], bool]:
        """Return (effective permissions set, is_custom_override) for the user in this org."""
        if user_id is not None:
            u_sub = user_subject(user_id)
            u_rows = (
                await session.execute(
                    select(RolePermission.resource, RolePermission.action).where(
                        RolePermission.org_id == org_id,
                        RolePermission.role_name == u_sub,
                    )
                )
            ).all()
            has_custom = any(
                r[0] == CUSTOM_USER_MARKER_RESOURCE and r[1] == CUSTOM_USER_MARKER_ACTION for r in u_rows
            )
            if has_custom:
                perms = frozenset(f"{r[0]}:{r[1]}" for r in u_rows if r[0] != CUSTOM_USER_MARKER_RESOURCE)
                return perms, True
        return await self.list_permissions_for_role(session, org_id, role), False

    async def set_user_permissions(
        self,
        session: AsyncSession,
        *,
        org_id: UUID,
        user_id: UUID,
        permissions: list[str] | None,
    ) -> list[str]:
        """
        Persist Odoo-style per-user module permissions inside FORCE RLS `role_permissions`.
        Pass `permissions=None` to clear custom overrides and revert to role defaults.
        """
        u_sub = user_subject(user_id)
        await session.execute(
            delete(RolePermission).where(
                RolePermission.org_id == org_id,
                RolePermission.role_name == u_sub,
            )
        )
        saved: list[str] = []
        if permissions is not None:
            session.add(
                RolePermission(
                    org_id=org_id,
                    role_name=u_sub,
                    resource=CUSTOM_USER_MARKER_RESOURCE,
                    action=CUSTOM_USER_MARKER_ACTION,
                )
            )
            seen: set[tuple[str, str]] = set()
            for raw in permissions:
                if ":" not in raw:
                    continue
                res_name, act_name = (part.strip() for part in raw.split(":", 1))
                if not res_name or not act_name or res_name == CUSTOM_USER_MARKER_RESOURCE:
                    continue
                pair = (res_name, act_name)
                if pair not in seen:
                    seen.add(pair)
                    session.add(
                        RolePermission(
                            org_id=org_id,
                            role_name=u_sub,
                            resource=res_name,
                            action=act_name,
                        )
                    )
                    saved.append(f"{res_name}:{act_name}")
        await session.flush()
        self.invalidate_org(org_id)
        return sorted(saved)
