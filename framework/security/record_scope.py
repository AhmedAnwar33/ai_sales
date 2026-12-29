from __future__ import annotations

from typing import Any

from sqlalchemy import or_

from framework.kernel.context import OrgContext

_FULL_ORG_VISIBILITY_ROLES = frozenset({"tenant_admin", "manager"})


class RecordScopePolicy:
    """
    Fine-grained Record-Level Scope layered ON TOP of PostgreSQL FORCE RLS.

    - PostgreSQL FORCE RLS guarantees hard organization isolation (`org_id`).
    - RecordScopePolicy enforces per-user ownership visibility inside an org:
      * `tenant_admin`, `manager`, or `is_superadmin`: sees all records in the active org.
      * `member`, `viewer`: sees only records owned by them (`owner_id == ctx.user_id`)
        plus optionally unassigned records (`owner_id IS NULL`).
    """

    @staticmethod
    def can_view_all_org_records(ctx: OrgContext) -> bool:
        return bool(ctx.is_superadmin or ctx.role in _FULL_ORG_VISIBILITY_ROLES)

    @classmethod
    def apply_owner_scope(
        cls,
        stmt: Any,
        owner_column: Any,
        ctx: OrgContext,
        *,
        include_unassigned: bool = True,
        force_mine_only: bool = False,
    ) -> Any:
        if force_mine_only:
            return stmt.where(owner_column == ctx.user_id)
        if cls.can_view_all_org_records(ctx):
            return stmt
        if include_unassigned:
            return stmt.where(or_(owner_column == ctx.user_id, owner_column.is_(None)))
        return stmt.where(owner_column == ctx.user_id)
