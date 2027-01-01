"""In-App Notifications REST API (`/api/v1/notifications/*`) enforced by FORCE RLS & Auth."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.notifications import NotificationService
from framework.web.auth_deps import get_current_org_context

router = APIRouter(tags=["notifications"])


class NotificationCreatePayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    body: str = Field(default="", max_length=1000)
    kind: str = Field(default="info", pattern="^(info|success|warning|error)$")
    link_url: str = Field(default="", max_length=320)
    broadcast: bool = True


@router.get("/api/v1/notifications")
async def list_notifications(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    unread_only: bool = Query(default=False),
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    svc: NotificationService = request.app.state.notification_service
    items = await svc.list_for_user(
        org_id=ctx.org_id, user_id=ctx.user_id, limit=limit, unread_only=unread_only
    )
    unread = await svc.unread_count(org_id=ctx.org_id, user_id=ctx.user_id)
    return {"unread_count": unread, "items": items}


@router.post("/api/v1/notifications", status_code=201)
async def create_notification(
    payload: NotificationCreatePayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    if not ctx.has_permission("users", "write") and ctx.role not in {"tenant_admin", "manager"}:
        raise AppError("auth.forbidden", status_code=403)
    svc: NotificationService = request.app.state.notification_service
    return await svc.notify(
        org_id=ctx.org_id,
        title=payload.title,
        body=payload.body,
        kind=payload.kind,
        user_id=None if payload.broadcast else ctx.user_id,
        link_url=payload.link_url,
        source_event="manual",
    )


@router.post("/api/v1/notifications/{notification_id}/read")
async def mark_notification_read(
    notification_id: UUID,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    svc: NotificationService = request.app.state.notification_service
    updated = await svc.mark_read(org_id=ctx.org_id, user_id=ctx.user_id, notification_id=notification_id)
    unread = await svc.unread_count(org_id=ctx.org_id, user_id=ctx.user_id)
    return {"updated": updated, "unread_count": unread}


@router.post("/api/v1/notifications/read-all")
async def mark_all_notifications_read(
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    svc: NotificationService = request.app.state.notification_service
    count = await svc.mark_all_read(org_id=ctx.org_id, user_id=ctx.user_id)
    return {"marked_read": count, "unread_count": 0}
