"""Tenant-isolated In-App Notifications (`core_notifications` with FORCE RLS) & EventBus bridge."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped

from framework.kernel.events import DomainEvent, EventBus
from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin, tenant_transaction

logger = structlog.get_logger(__name__)

_VALID_KINDS = frozenset({"info", "success", "warning", "error"})


class Notification(CoreBase, TenantMixin):
    """In-app notification record (`user_id=None` means org-wide broadcast to all org members)."""

    __tablename__ = "core_notifications"

    id: Mapped[UUID] = fields.Id()
    user_id: Mapped[UUID | None] = fields.Many2one("users", required=False, ondelete="CASCADE")
    kind: Mapped[str] = fields.Selection(("info", "success", "warning", "error"), default="info", max_length=24)
    title: Mapped[str] = fields.Char(200, required=True, default=None)
    body: Mapped[str] = fields.Text(default="")
    link_url: Mapped[str] = fields.Char(320, default="")
    source_event: Mapped[str] = fields.Char(120, default="")
    is_read: Mapped[bool] = fields.Boolean(default=False)
    read_at: Mapped[datetime | None] = fields.Datetime(required=False)


def _serialize_notification(row: Notification) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "org_id": str(row.org_id),
        "user_id": str(row.user_id) if row.user_id else "",
        "kind": row.kind,
        "title": row.title,
        "body": row.body,
        "link_url": row.link_url,
        "source_event": row.source_event,
        "is_read": bool(row.is_read),
        "read_at": row.read_at.isoformat() if row.read_at else "",
        "created_at": row.created_at.isoformat() if row.created_at else "",
    }


_EVENT_NOTIFICATION_TEMPLATES: dict[str, tuple[str, str, str]] = {
    "ai_sales.lead_interested": ("success", "عميل مهتم جديد", "/app/ai-sales-inbox"),
    "ai_sales.opportunity_handed_off": ("info", "تم تسليم فرصة مبيعات", "/app/ai-sales?view=kanban"),
    "ai_sales.hitl_pending": ("warning", "موافقة بشرية (HITL) مطلوبة", "/app/ai-sales-approvals"),
    "ai_sales.campaign_paused_bounce": ("error", "إيقاف تلقائي لحملة بسبب الارتداد", "/app/ai-sales-studio"),
    "ai_sales.unsubscribe_one_click": ("warning", "إلغاء اشتراك فوري (PDPL)", "/app/ai-sales-settings?tab=brain"),
    "contacts.created": ("info", "تمت إضافة جهة اتصال جديدة", "/app/contacts"),
    "contacts.stage_changed": ("info", "تحديث مرحلة جهة اتصال", "/app/contacts"),
}


class NotificationService:
    """Stores and retrieves per-tenant in-app notifications strictly inside PostgreSQL FORCE RLS."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def notify(
        self,
        *,
        org_id: UUID,
        title: str,
        body: str = "",
        kind: str = "info",
        user_id: UUID | None = None,
        link_url: str = "",
        source_event: str = "",
    ) -> dict[str, Any]:
        safe_kind = kind if kind in _VALID_KINDS else "info"
        safe_user = None if (user_id is None or user_id.int == 0) else user_id
        async with tenant_transaction(org_id, self._sf) as session:
            rec = Notification(
                org_id=org_id,
                user_id=safe_user,
                kind=safe_kind,
                title=title.strip()[:200],
                body=(body or "").strip()[:1000],
                link_url=(link_url or "").strip()[:320],
                source_event=(source_event or "").strip()[:120],
            )
            session.add(rec)
            await session.flush()
            return _serialize_notification(rec)

    async def list_for_user(
        self,
        *,
        org_id: UUID,
        user_id: UUID,
        limit: int = 20,
        unread_only: bool = False,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        stmt = select(Notification).where(
            or_(Notification.user_id.is_(None), Notification.user_id == user_id)
        )
        if unread_only:
            stmt = stmt.where(Notification.is_read.is_(False))
        stmt = stmt.order_by(Notification.created_at.desc()).limit(safe_limit)
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_notification(r) for r in rows]

    async def unread_count(self, *, org_id: UUID, user_id: UUID) -> int:
        stmt = select(func.count(Notification.id)).where(
            or_(Notification.user_id.is_(None), Notification.user_id == user_id),
            Notification.is_read.is_(False),
        )
        async with tenant_transaction(org_id, self._sf) as session:
            return int((await session.execute(stmt)).scalar_one() or 0)

    async def mark_read(self, *, org_id: UUID, user_id: UUID, notification_id: UUID) -> bool:
        now = datetime.now(UTC)
        async with tenant_transaction(org_id, self._sf) as session:
            res = await session.execute(
                update(Notification)
                .where(
                    Notification.id == notification_id,
                    or_(Notification.user_id.is_(None), Notification.user_id == user_id),
                )
                .values(is_read=True, read_at=now)
            )
            return bool(getattr(res, "rowcount", 0))

    async def mark_all_read(self, *, org_id: UUID, user_id: UUID) -> int:
        now = datetime.now(UTC)
        async with tenant_transaction(org_id, self._sf) as session:
            res = await session.execute(
                update(Notification)
                .where(
                    or_(Notification.user_id.is_(None), Notification.user_id == user_id),
                    Notification.is_read.is_(False),
                )
                .values(is_read=True, read_at=now)
            )
            return int(getattr(res, "rowcount", 0) or 0)

    def register_on_bus(self, event_bus: EventBus) -> None:
        """Auto-create tenant notifications when key platform/module DomainEvents occur."""

        async def _on_event(event: DomainEvent) -> None:
            tmpl = _EVENT_NOTIFICATION_TEMPLATES.get(event.name)
            if tmpl is None or event.org_id is None:
                return
            kind, title, default_link = tmpl
            payload = event.payload or {}
            detail = str(
                payload.get("company_name")
                or payload.get("full_name")
                or payload.get("email")
                or payload.get("message")
                or payload.get("id")
                or ""
            )
            link = str(payload.get("link_url") or default_link)
            if payload.get("lead_id") and event.name.startswith("ai_sales."):
                link = f"/app/ai-sales/{payload['lead_id']}"
            try:
                await self.notify(
                    org_id=event.org_id,
                    title=title,
                    body=detail,
                    kind=kind,
                    link_url=link,
                    source_event=event.name,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("notification_event_capture_failed", event=event.name, error=str(exc))

        for ev_name in _EVENT_NOTIFICATION_TEMPLATES:
            event_bus.subscribe(ev_name, _on_event)
