from __future__ import annotations

from uuid import UUID

import casbin
from casbin.model import Model
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framework.security.models import RolePermission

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
        ("contacts", "read"),
        ("contacts", "write"),
    ],
    "manager": [
        ("users", "read"),
        ("audit", "read"),
        ("agents", "run"),
        ("hitl", "approve"),
        ("contacts", "read"),
        ("contacts", "write"),
    ],
    "member": [
        ("agents", "run"),
        ("contacts", "read"),
        ("contacts", "write"),
    ],
    "viewer": [
        ("contacts", "read"),
    ],
}


def build_enforcer_from_policies(policies: list[tuple[str, str, str, str]]) -> casbin.Enforcer:
    """Create an in-memory PyCasbin domain enforcer loaded with (role, org_id, resource, action) tuples."""
    model = Model()
    model.load_model_from_text(_RBAC_DOMAIN_MODEL)
    enforcer = casbin.Enforcer(model)
    for role_name, dom, resource, action in policies:
        enforcer.add_policy(role_name, dom, resource, action)
    return enforcer


class CasbinRBACService:
    """Multi-tenant PyCasbin RBAC service with per-org in-memory cache and instant invalidation."""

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
        is_superadmin: bool = False,
    ) -> bool:
        if is_superadmin:
            return True
        enforcer = await self.get_enforcer(session, org_id)
        return bool(enforcer.enforce(role, str(org_id), resource, action))

    async def list_permissions_for_role(self, session: AsyncSession, org_id: UUID, role: str) -> frozenset[str]:
        rows = (
            await session.execute(
                select(RolePermission.resource, RolePermission.action).where(
                    RolePermission.org_id == org_id,
                    RolePermission.role_name == role,
                )
            )
        ).all()
        return frozenset(f"{r[0]}:{r[1]}" for r in rows)
