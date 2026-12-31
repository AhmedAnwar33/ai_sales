from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.runtime.automation_models import ChatterMessage
from framework.runtime.db import tenant_transaction


def compute_field_changes(
    old_values: dict[str, Any],
    new_values: dict[str, Any],
    *,
    tracked_fields: tuple[str, ...],
) -> dict[str, dict[str, Any]]:
    """Compute a clean `{field: {'from': old, 'to': new}}` diff for tracked fields."""
    changes: dict[str, dict[str, Any]] = {}
    for fname in tracked_fields:
        before = old_values.get(fname)
        after = new_values.get(fname)
        if before != after:
            changes[fname] = {"from": before, "to": after}
    return changes


class ChatterService:
    """Tenant-isolated Unified Chatter & Field-Tracking service usable by core & any business module."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    def _serialize(row: ChatterMessage) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "org_id": str(row.org_id),
            "model_name": row.model_name,
            "record_id": row.record_id,
            "message_type": row.message_type,
            "author_id": str(row.author_id) if row.author_id else "",
            "author_name": row.author_name,
            "body": row.body,
            "changes": row.changes_json or {},
            "created_at": row.created_at.isoformat(),
        }

    async def post_message(
        self,
        *,
        org_id: UUID,
        model_name: str,
        record_id: str | UUID,
        body: str,
        message_type: str = "comment",
        author_id: UUID | None = None,
        author_name: str = "System",
        changes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        safe_author_id = None if (author_id is None or author_id.int == 0) else author_id
        async with tenant_transaction(org_id, self._sf) as session:
            msg = ChatterMessage(
                org_id=org_id,
                model_name=model_name.strip(),
                record_id=str(record_id).strip(),
                message_type=message_type,
                author_id=safe_author_id,
                author_name=author_name.strip() or "System",
                body=body.strip(),
                changes_json=dict(changes or {}),
            )
            session.add(msg)
            await session.flush()
            return self._serialize(msg)

    async def track_changes(
        self,
        *,
        org_id: UUID,
        model_name: str,
        record_id: str | UUID,
        old_values: dict[str, Any],
        new_values: dict[str, Any],
        tracked_fields: tuple[str, ...],
        author_id: UUID | None = None,
        author_name: str = "System",
        summary: str = "",
    ) -> dict[str, Any] | None:
        diff = compute_field_changes(old_values, new_values, tracked_fields=tracked_fields)
        if not diff:
            return None
        body = summary or f"Updated fields: {', '.join(diff.keys())}"
        return await self.post_message(
            org_id=org_id,
            model_name=model_name,
            record_id=record_id,
            body=body,
            message_type="tracking",
            author_id=author_id,
            author_name=author_name,
            changes=diff,
        )

    async def list_messages(
        self,
        *,
        org_id: UUID,
        model_name: str,
        record_id: str | UUID,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(
                    select(ChatterMessage)
                    .where(
                        ChatterMessage.model_name == model_name.strip(),
                        ChatterMessage.record_id == str(record_id).strip(),
                    )
                    .order_by(ChatterMessage.created_at.desc())
                    .limit(limit)
                )
            ).scalars().all()
        return [self._serialize(r) for r in rows]
