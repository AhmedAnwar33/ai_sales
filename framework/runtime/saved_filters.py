from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.runtime.db import tenant_transaction
from framework.runtime.p2_models import SavedFilter


class SavedFilterService:
    """Tenant-isolated Favorite Searches (Filters + Group By + Query) service."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    def _serialize(row: SavedFilter) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "action_id": row.action_id,
            "name": row.name,
            "user_id": str(row.user_id) if row.user_id else "",
            "is_shared": row.is_shared,
            "is_default": row.is_default,
            "query_params": row.query_params_json or {},
            "created_at": row.created_at.isoformat(),
        }

    async def list_filters(
        self,
        *,
        org_id: UUID,
        action_id: str,
        user_id: UUID,
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(
                    select(SavedFilter)
                    .where(
                        SavedFilter.action_id == action_id,
                        or_(SavedFilter.is_shared.is_(True), SavedFilter.user_id == user_id),
                    )
                    .order_by(SavedFilter.is_default.desc(), SavedFilter.created_at.desc())
                )
            ).scalars().all()
        return [self._serialize(r) for r in rows]

    async def create_filter(
        self,
        *,
        org_id: UUID,
        action_id: str,
        name: str,
        user_id: UUID,
        query_params: dict[str, Any],
        is_shared: bool = False,
        is_default: bool = False,
    ) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            rec = SavedFilter(
                org_id=org_id,
                action_id=action_id.strip(),
                name=name.strip(),
                user_id=user_id,
                is_shared=is_shared,
                is_default=is_default,
                query_params_json=dict(query_params),
            )
            session.add(rec)
            await session.flush()
            return self._serialize(rec)

    async def delete_filter(self, *, org_id: UUID, filter_id: UUID, user_id: UUID) -> None:
        async with tenant_transaction(org_id, self._sf) as session:
            await session.execute(
                delete(SavedFilter).where(
                    SavedFilter.id == filter_id,
                    or_(SavedFilter.user_id == user_id, SavedFilter.is_shared.is_(True)),
                )
            )
