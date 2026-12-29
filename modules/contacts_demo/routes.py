from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.security.service import AuthService
from framework.web.auth_deps import require_permission
from framework.web.routes_web import _redirect_to_login, _render_dual_mode, _try_resolve_web_ctx
from modules.contacts_demo.service import ContactsService
from modules.contacts_demo.views import CONTACT_FORM_VIEW_ID

api_router = APIRouter(prefix="/api/v1/contacts", tags=["Contacts Module"])
web_router = APIRouter(include_in_schema=False)


class CreateContactReq(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: str = Field(min_length=5, max_length=255)
    phone: str = Field(default="", max_length=64)
    company: str = Field(default="", max_length=160)
    stage: str = Field(default="lead", max_length=32)
    notes: str = ""
    owner_id: str | None = None
    tag_ids: list[str] | None = None


class AddActivityReq(BaseModel):
    activity_type: str = Field(default="call", max_length=32)
    summary: str = Field(min_length=2, max_length=255)


def _get_service(request: Request) -> ContactsService:
    return ContactsService(
        request.app.state.session_factory,
        event_bus=request.app.state.event_bus,
        chatter=getattr(request.app.state, "chatter_service", None),
        sequences=getattr(request.app.state, "sequence_service", None),
    )


def _parse_optional_uuid(raw: str | None) -> UUID | None:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    try:
        return UUID(cleaned)
    except ValueError as exc:
        raise AppError("contacts.invalid_id", status_code=400) from exc


def _parse_uuid_list(values: list[str] | None) -> list[UUID]:
    parsed: list[UUID] = []
    for raw in values or []:
        uid = _parse_optional_uuid(raw)
        if uid is not None:
            parsed.append(uid)
    return parsed


def _validate_contact_fields(full_name: str, email: str, stage: str) -> None:
    errors: list[dict[str, str]] = []
    if len(full_name.strip()) < 2:
        errors.append(
            {"field": "full_name", "message": "الاسم الكامل يجب أن يكون حرفين على الأقل / Full name must be at least 2 characters."}
        )
    if "@" not in email or "." not in email.split("@")[-1]:
        errors.append(
            {"field": "email", "message": "يرجى إدخال بريد إلكتروني صحيح / Please enter a valid email address."}
        )
    if stage not in {"lead", "qualified", "customer"}:
        errors.append({"field": "stage", "message": "المرحلة غير صالحة / Invalid stage value."})
    if errors:
        raise AppError("validation.failed", status_code=422, params={"fields": errors})


@api_router.get("/tags")
async def list_tags(
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "read")),
) -> dict[str, Any]:
    svc = _get_service(request)
    return {"tags": await svc.ensure_and_list_tags(ctx.org_id)}


@api_router.get("")
async def list_contacts(
    request: Request,
    q: str = "",
    mine: bool = False,
    ctx: OrgContext = Depends(require_permission("contacts", "read")),
) -> dict[str, Any]:
    svc = _get_service(request)
    return {"contacts": await svc.list_contacts(ctx.org_id, search=q, actor=ctx, mine_only=mine)}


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
        owner_id=_parse_optional_uuid(req.owner_id),
        tag_ids=_parse_uuid_list(req.tag_ids) if req.tag_ids is not None else None,
    )


@api_router.get("/{contact_id}")
async def get_contact(
    contact_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "read")),
) -> dict[str, Any]:
    uid = _parse_optional_uuid(contact_id)
    assert uid is not None
    return await _get_service(request).get_contact(ctx.org_id, uid)


@api_router.post("/{contact_id}/activities", status_code=201)
async def add_contact_activity_api(
    contact_id: str,
    req: AddActivityReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> dict[str, Any]:
    uid = _parse_optional_uuid(contact_id)
    assert uid is not None
    return await _get_service(request).add_activity(
        actor=ctx,
        contact_id=uid,
        activity_type=req.activity_type,
        summary=req.summary,
    )


@api_router.delete("/{contact_id}")
async def delete_contact(
    contact_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> dict[str, str]:
    uid = _parse_optional_uuid(contact_id)
    assert uid is not None
    await _get_service(request).delete_contact(actor=ctx, contact_id=uid)
    return {"status": "deleted"}


async def _render_contact_sheet(
    request: Request,
    *,
    ctx: OrgContext,
    contact_id: UUID | None,
) -> Response:
    svc = _get_service(request)
    auth_service: AuthService = request.app.state.auth_service
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")

    all_tags = await svc.ensure_and_list_tags(ctx.org_id)
    org_users = await auth_service.list_org_users(ctx.org_id)

    is_create = contact_id is None
    if is_create:
        contact: dict[str, Any] = {
            "id": "",
            "full_name": "",
            "email": "",
            "phone": "",
            "company": "",
            "stage": "lead",
            "notes": "",
            "owner_id": str(ctx.user_id),
            "owner_name": "",
            "tags": [],
            "tag_ids": [],
            "activities": [],
            "created_at": "",
        }
    else:
        assert contact_id is not None
        contact = await svc.get_contact(ctx.org_id, contact_id)

    section_label = i18n.gettext("contacts.title", locale=locale)
    page_label = i18n.gettext("ui.new_record", locale=locale) if is_create else contact["full_name"]
    form_action = "/app/contacts/new" if is_create else f"/app/contacts/{contact['id']}"
    view = request.app.state.view_registry.require(CONTACT_FORM_VIEW_ID)
    chatter_messages: list[dict[str, Any]] = []
    if not is_create and hasattr(request.app.state, "chatter_service"):
        chatter_messages = await request.app.state.chatter_service.list_messages(
            org_id=ctx.org_id,
            model_name="contacts_demo.contact",
            record_id=contact["id"],
        )

    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/generic_form.html",
        page_title=f"{page_label} — {section_label}",
        active_slug="contacts",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": section_label, "url": "/app/contacts"},
            {"label": page_label, "url": form_action},
        ],
        extra_context={
            "view": view,
            "form_mode": "create" if is_create else "detail",
            "form_action": form_action,
            "record": contact,
            "chatter_messages": chatter_messages,
            "chatter_post_url": "" if is_create else f"/app/chatter/contacts_demo.contact/{contact['id']}",
            "options": {
                "all_tags": all_tags,
                "org_users": org_users,
            },
        },
    )


@web_router.get("/app/contacts/new")
async def contact_create_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    return await _render_contact_sheet(request, ctx=ctx, contact_id=None)


@web_router.get("/app/contacts/{contact_id}/pdf")
async def contact_pdf_export(contact_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    uid = _parse_optional_uuid(contact_id)
    assert uid is not None
    contact = await _get_service(request).get_contact(ctx.org_id, uid)
    locale = getattr(request.state, "locale", "ar")
    from datetime import UTC, datetime

    pdf_bytes = await request.app.state.document_service.render_pdf(
        "documents/contact_brief.html",
        {
            "locale": locale,
            "record": contact,
            "org_name": "AI-First Application Platform",
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        },
    )
    filename = (contact.get("code") or str(uid)).replace("/", "-")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}.pdf"'},
    )


@web_router.get("/app/contacts/{contact_id}")
async def contact_detail_page(contact_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    uid = _parse_optional_uuid(contact_id)
    return await _render_contact_sheet(request, ctx=ctx, contact_id=uid)


async def _save_contact_from_web(
    request: Request,
    *,
    ctx: OrgContext,
    contact_id: UUID | None,
) -> Response:
    form = await request.form()
    full_name = str(form.get("full_name") or "")
    email = str(form.get("email") or "")
    company = str(form.get("company") or "")
    phone = str(form.get("phone") or "")
    stage = str(form.get("stage") or "lead")
    notes = str(form.get("notes") or "")
    owner_id = _parse_optional_uuid(str(form.get("owner_id") or ""))
    tag_ids = _parse_uuid_list([str(v) for v in form.getlist("tag_ids")])

    _validate_contact_fields(full_name, email, stage)
    svc = _get_service(request)

    if contact_id is None:
        saved = await svc.create_contact(
            actor=ctx,
            full_name=full_name,
            email=email,
            company=company,
            phone=phone,
            stage=stage,
            notes=notes,
            owner_id=owner_id,
            tag_ids=tag_ids,
        )
    else:
        saved = await svc.update_contact(
            actor=ctx,
            contact_id=contact_id,
            full_name=full_name,
            email=email,
            company=company,
            phone=phone,
            stage=stage,
            notes=notes,
            owner_id=owner_id,
            tag_ids=tag_ids,
        )

    target = f"/app/contacts/{saved['id']}"
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


@web_router.post("/app/contacts/new")
async def create_contact_from_web(
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> Response:
    return await _save_contact_from_web(request, ctx=ctx, contact_id=None)


@web_router.post("/app/contacts/{contact_id}")
async def update_contact_from_web(
    contact_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> Response:
    uid = _parse_optional_uuid(contact_id)
    return await _save_contact_from_web(request, ctx=ctx, contact_id=uid)


@web_router.post("/app/contacts/{contact_id}/move-stage")
async def move_contact_stage_from_kanban(
    contact_id: str,
    request: Request,
    stage: str = Form(...),
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> dict[str, Any]:
    uid = _parse_optional_uuid(contact_id)
    assert uid is not None
    updated = await _get_service(request).update_stage(actor=ctx, contact_id=uid, stage=stage)
    return {"id": updated["id"], "stage": updated["stage"]}


@web_router.post("/app/contacts/{contact_id}/activities")
async def add_activity_from_web(
    contact_id: str,
    request: Request,
    activity_type: str = Form(default="call"),
    summary: str = Form(default=""),
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> Response:
    uid = _parse_optional_uuid(contact_id)
    assert uid is not None
    if len(summary.strip()) < 2:
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": "summary", "message": "يرجى إدخال ملخص النشاط / Activity summary is required."}]},
        )
    await _get_service(request).add_activity(
        actor=ctx,
        contact_id=uid,
        activity_type=activity_type,
        summary=summary,
    )
    target = f"/app/contacts/{uid}"
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


@web_router.post("/app/contacts/{contact_id}/activities/{activity_id}/toggle")
async def toggle_activity_from_web(
    contact_id: str,
    activity_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> Response:
    cid = _parse_optional_uuid(contact_id)
    aid = _parse_optional_uuid(activity_id)
    assert cid is not None and aid is not None
    await _get_service(request).toggle_activity(actor=ctx, contact_id=cid, activity_id=aid)
    target = f"/app/contacts/{cid}"
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


@web_router.post("/app/contacts/{contact_id}/activities/{activity_id}/delete")
async def delete_activity_from_web(
    contact_id: str,
    activity_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
) -> Response:
    cid = _parse_optional_uuid(contact_id)
    aid = _parse_optional_uuid(activity_id)
    assert cid is not None and aid is not None
    await _get_service(request).delete_activity(actor=ctx, contact_id=cid, activity_id=aid)
    target = f"/app/contacts/{cid}"
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)
