from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.web.auth_deps import require_permission
from modules.contacts_demo.service import ContactsService

api_router = APIRouter(prefix="/api/v1/contacts", tags=["Contacts Module"])
web_router = APIRouter(include_in_schema=False)


class CreateContactReq(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: str = Field(min_length=5, max_length=255)
    phone: str = Field(default="", max_length=64)
    company: str = Field(default="", max_length=160)
    stage: str = Field(default="lead", max_length=32)
    notes: str = ""


def _get_service(request: Request) -> ContactsService:
    return ContactsService(request.app.state.session_factory, event_bus=request.app.state.event_bus)


@api_router.get("")
async def list_contacts(
    request: Request,
    q: str = "",
    ctx: OrgContext = Depends(require_permission("contacts", "read")),
) -> dict[str, Any]:
    svc = _get_service(request)
    return {"contacts": await svc.list_contacts(ctx.org_id, search=q)}


@api_router.post("", status_code=201)
async def create_contact(
    req: CreateContactReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> dict[str, Any]:
    svc = _get_service(request)
    return await svc.create_contact(
        actor=ctx,
        full_name=req.full_name,
        email=req.email,
        phone=req.phone,
        company=req.company,
        stage=req.stage,
        notes=req.notes,
    )


@api_router.get("/{contact_id}")
async def get_contact(
    contact_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "read")),
) -> dict[str, Any]:
    try:
        uid = UUID(contact_id)
    except ValueError as exc:
        raise AppError("contacts.invalid_id", status_code=400) from exc
    svc = _get_service(request)
    return await svc.get_contact(ctx.org_id, uid)


@api_router.delete("/{contact_id}")
async def delete_contact(
    contact_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> dict[str, str]:
    try:
        uid = UUID(contact_id)
    except ValueError as exc:
        raise AppError("contacts.invalid_id", status_code=400) from exc
    svc = _get_service(request)
    await svc.delete_contact(actor=ctx, contact_id=uid)
    return {"status": "deleted"}


@web_router.post("/app/contacts/new")
async def create_contact_from_web(
    request: Request,
    full_name: str = Form(default=""),
    email: str = Form(default=""),
    company: str = Form(default=""),
    phone: str = Form(default=""),
    stage: str = Form(default="lead"),
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> Response:
    errors: list[dict[str, str]] = []
    if len(full_name.strip()) < 2:
        errors.append({"field": "full_name", "message": "الاسم الكامل يجب أن يكون حرفين على الأقل / Full name must be at least 2 characters."})
    if "@" not in email or "." not in email.split("@")[-1]:
        errors.append({"field": "email", "message": "يرجى إدخال بريد إلكتروني صحيح / Please enter a valid email address."})
    if stage not in {"lead", "qualified", "customer"}:
        errors.append({"field": "stage", "message": "المرحلة غير صالحة / Invalid stage value."})
    if errors:
        raise AppError("validation.failed", status_code=422, params={"fields": errors})

    svc = _get_service(request)
    created = await svc.create_contact(
        actor=ctx,
        full_name=full_name,
        email=email,
        company=company,
        phone=phone,
        stage=stage,
    )
    target = f"/app/contacts/{created['id']}"
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)
