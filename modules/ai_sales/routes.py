from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.security.service import AuthService
from framework.web.auth_deps import require_permission
from framework.web.routes_web import _redirect_to_login, _render_dual_mode, _try_resolve_web_ctx
from modules.ai_sales.service import AISalesService
from modules.ai_sales.views import AI_SALES_CAMPAIGN_FORM_VIEW_ID, AI_SALES_LEAD_FORM_VIEW_ID

api_router = APIRouter(prefix="/api/v1/ai-sales", tags=["AI Sales Module"])
web_router = APIRouter(include_in_schema=False)


class CreateCampaignReq(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    sector: str = "construction"
    country: str = "EG"
    city: str = "Cairo"
    min_employees: int = 20
    max_employees: int = 500


class CreateLeadReq(BaseModel):
    company_name: str = Field(min_length=2, max_length=180)
    domain: str = ""
    sector: str = "construction"
    country: str = "EG"
    city: str = "Cairo"
    estimated_employees: int = 50
    branch_count: int = 1
    current_erp: str = "Excel / Manual"
    signal_text: str = ""
    notes: str = ""
    owner_id: str | None = None


class AddDecisionMakerReq(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    job_title: str = ""
    official_email: str = ""
    phone: str = ""
    linkedin_url: str = ""
    employer_raw: str = ""
    employer_domain: str = ""
    whatsapp_opt_in: bool = False


class SendOutreachReq(BaseModel):
    channel: str = "email"
    subject: str = ""
    body: str = ""


class InboundReplyReq(BaseModel):
    body: str = Field(min_length=2, max_length=4000)
    channel: str = "email"


class HandoffReq(BaseModel):
    owner_id: str | None = None
    summary: str = ""


class ImportCsvReq(BaseModel):
    csv_text: str = Field(min_length=5)
    campaign_id: str | None = None


def _get_service(request: Request) -> AISalesService:
    return AISalesService(
        request.app.state.session_factory,
        event_bus=request.app.state.event_bus,
        chatter=getattr(request.app.state, "chatter_service", None),
        sequences=getattr(request.app.state, "sequence_service", None),
        agent_runtime=getattr(request.app.state, "agent_runtime", None),
        auth_service=getattr(request.app.state, "auth_service", None),
        llm_gateway=getattr(request.app.state, "llm_gateway", None),
        rag_service=getattr(request.app.state, "rag_service", None),
        smtp_factory=getattr(request.app.state, "ai_sales_test_smtp_factory", None),
        http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )


def _parse_uuid(raw: str | None) -> UUID | None:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    try:
        return UUID(cleaned)
    except ValueError as exc:
        raise AppError("ai_sales.invalid_id", status_code=400) from exc


def _web_redirect(request: Request, target: str) -> Response:
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


# =============================================================================
# REST API (/api/v1/ai-sales/*)
# =============================================================================


@api_router.get("/campaigns")
async def list_campaigns_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return {"campaigns": await _get_service(request).list_campaigns(ctx.org_id)}


@api_router.post("/campaigns", status_code=201)
async def create_campaign_api(
    req: CreateCampaignReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_service(request).create_campaign(actor=ctx, **req.model_dump())


@api_router.post("/discover", status_code=201)
async def run_discovery_api(
    request: Request,
    campaign_id: str | None = None,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    leads = await _get_service(request).run_campaign_discovery(actor=ctx, campaign_id=_parse_uuid(campaign_id))
    return {"discovered_count": len(leads), "leads": leads}


@api_router.get("/leads")
async def list_leads_api(
    request: Request,
    q: str = "",
    mine: bool = False,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return {"leads": await _get_service(request).list_leads(ctx.org_id, search=q, actor=ctx, mine_only=mine)}


@api_router.post("/leads", status_code=201)
async def create_lead_api(
    req: CreateLeadReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_service(request).create_lead(
        actor=ctx,
        company_name=req.company_name,
        domain=req.domain,
        sector=req.sector,
        country=req.country,
        city=req.city,
        estimated_employees=req.estimated_employees,
        branch_count=req.branch_count,
        current_erp=req.current_erp,
        signal_text=req.signal_text,
        notes=req.notes,
        owner_id=_parse_uuid(req.owner_id),
    )


@api_router.post("/leads/import-csv", status_code=201)
async def import_leads_csv_api(
    req: ImportCsvReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_service(request).import_leads_csv(
        actor=ctx,
        csv_text=req.csv_text,
        campaign_id=_parse_uuid(req.campaign_id),
    )


@api_router.get("/leads/{lead_id}")
async def get_lead_api(
    lead_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    return await _get_service(request).get_lead(ctx.org_id, uid)


@api_router.post("/leads/{lead_id}/decision-makers", status_code=201)
async def add_dm_api(
    lead_id: str,
    req: AddDecisionMakerReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    return await _get_service(request).add_decision_maker(actor=ctx, lead_id=uid, **req.model_dump())


@api_router.post("/leads/{lead_id}/outreach", status_code=201)
async def send_outreach_api(
    lead_id: str,
    req: SendOutreachReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    return await _get_service(request).send_outreach(actor=ctx, lead_id=uid, **req.model_dump())


@api_router.post("/leads/{lead_id}/reply", status_code=201)
async def inbound_reply_api(
    lead_id: str,
    req: InboundReplyReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    return await _get_service(request).process_inbound_reply(actor=ctx, lead_id=uid, **req.model_dump())


@api_router.post("/leads/{lead_id}/handoff")
async def handoff_lead_api(
    lead_id: str,
    req: HandoffReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "handoff")),
) -> dict[str, Any]:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    return await _get_service(request).handoff_to_human(
        actor=ctx, lead_id=uid, owner_id=_parse_uuid(req.owner_id), summary=req.summary
    )


# =============================================================================
# Web UI (/app/ai-sales/* & /app/ai-sales-campaigns/*)
# =============================================================================


async def _render_lead_sheet(request: Request, *, ctx: OrgContext, lead_id: UUID | None) -> Response:
    svc = _get_service(request)
    auth_service: AuthService = request.app.state.auth_service
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    org_users = await auth_service.list_org_users(ctx.org_id)

    is_create = lead_id is None
    if is_create:
        lead: dict[str, Any] = {
            "id": "",
            "code": "",
            "company_name": "",
            "domain": "",
            "sector": "construction",
            "country": "EG",
            "city": "Cairo",
            "estimated_employees": 50,
            "branch_count": 1,
            "current_erp": "Excel / Manual",
            "stage": "discovered",
            "temperature": "cold",
            "company_fit_pct": 0,
            "buying_intent_pct": 0,
            "contact_confidence_pct": 0,
            "total_score": 0,
            "signals": [],
            "signal_tags": [],
            "owner_id": str(ctx.user_id),
            "owner_name": "",
            "notes": "",
            "handoff_summary": "",
            "decision_makers": [],
            "outreach_messages": [],
        }
        chatter_messages: list[dict[str, Any]] = []
    else:
        assert lead_id is not None
        lead = await svc.get_lead(ctx.org_id, lead_id)
        chatter_messages = await request.app.state.chatter_service.list_messages(
            org_id=ctx.org_id, model_name="ai_sales.lead", record_id=lead["id"]
        )

    section_label = i18n.gettext("ai_sales.leads_title", locale=locale)
    page_label = i18n.gettext("ui.new_record", locale=locale) if is_create else lead["company_name"]
    form_action = "/app/ai-sales/new" if is_create else f"/app/ai-sales/{lead['id']}"
    view = request.app.state.view_registry.require(AI_SALES_LEAD_FORM_VIEW_ID)

    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/generic_form.html",
        page_title=f"{page_label} — {section_label}",
        active_slug="ai-sales",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": section_label, "url": "/app/ai-sales"},
            {"label": page_label, "url": form_action},
        ],
        extra_context={
            "view": view,
            "form_mode": "create" if is_create else "detail",
            "form_action": form_action,
            "record": lead,
            "chatter_messages": chatter_messages,
            "chatter_post_url": "" if is_create else f"/app/chatter/ai_sales.lead/{lead['id']}",
            "options": {"org_users": org_users},
        },
    )


@web_router.get("/app/ai-sales/new")
async def lead_create_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    return await _render_lead_sheet(request, ctx=ctx, lead_id=None)


@web_router.post("/app/ai-sales/new")
async def lead_create_submit(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> Response:
    form = await request.form()
    company_name = str(form.get("company_name") or "").strip()
    if len(company_name) < 2:
        raise AppError("validation.failed", status_code=422, params={"fields": [{"field": "company_name", "message": "Company name is required."}]})
    saved = await _get_service(request).create_lead(
        actor=ctx,
        company_name=company_name,
        domain=str(form.get("domain") or ""),
        sector=str(form.get("sector") or "construction"),
        country=str(form.get("country") or "EG"),
        city=str(form.get("city") or "Cairo"),
        estimated_employees=int(str(form.get("estimated_employees") or "50") or "50"),
        branch_count=int(str(form.get("branch_count") or "1") or "1"),
        current_erp=str(form.get("current_erp") or ""),
        owner_id=_parse_uuid(str(form.get("owner_id") or "")),
        notes=str(form.get("notes") or ""),
    )
    return _web_redirect(request, f"/app/ai-sales/{saved['id']}")


@web_router.get("/app/ai-sales/{lead_id}/pdf")
async def lead_pdf_export(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    uid = _parse_uuid(lead_id)
    assert uid is not None
    lead = await _get_service(request).get_lead(ctx.org_id, uid)
    locale = getattr(request.state, "locale", "ar")
    pdf_bytes = await request.app.state.document_service.render_pdf(
        "ai_sales/lead_dossier_pdf.html",
        {
            "locale": locale,
            "record": lead,
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        },
    )
    filename = (lead.get("code") or str(uid)).replace("/", "-")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}.pdf"'},
    )


@web_router.get("/app/ai-sales/{lead_id}")
async def lead_detail_page(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    return await _render_lead_sheet(request, ctx=ctx, lead_id=_parse_uuid(lead_id))


@web_router.post("/app/ai-sales/{lead_id}")
async def lead_update_submit(
    lead_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> Response:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    form = await request.form()
    company_name = str(form.get("company_name") or "").strip()
    if len(company_name) < 2:
        raise AppError("validation.failed", status_code=422, params={"fields": [{"field": "company_name", "message": "Company name is required."}]})
    await _get_service(request).update_lead(
        actor=ctx,
        lead_id=uid,
        company_name=company_name,
        domain=str(form.get("domain") or ""),
        sector=str(form.get("sector") or "construction"),
        country=str(form.get("country") or "EG"),
        city=str(form.get("city") or "Cairo"),
        estimated_employees=int(str(form.get("estimated_employees") or "50") or "50"),
        branch_count=int(str(form.get("branch_count") or "1") or "1"),
        current_erp=str(form.get("current_erp") or ""),
        stage=str(form.get("stage") or "scored"),
        owner_id=_parse_uuid(str(form.get("owner_id") or "")),
        notes=str(form.get("notes") or ""),
    )
    return _web_redirect(request, f"/app/ai-sales/{uid}")


@web_router.post("/app/ai-sales/{lead_id}/move-stage")
async def move_lead_stage_kanban(
    lead_id: str,
    request: Request,
    stage: str = Form(...),
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    updated = await _get_service(request).update_stage(actor=ctx, lead_id=uid, stage=stage)
    return {"id": updated["id"], "stage": updated["stage"]}


@web_router.post("/app/ai-sales/{lead_id}/decision-makers")
async def add_dm_from_web(
    lead_id: str,
    request: Request,
    activity_type: str = Form(default="CEO"),
    summary: str = Form(default=""),
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> Response:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    parts = [p.strip() for p in summary.split("|")]
    full_name = parts[0] if parts else ""
    email = parts[1] if len(parts) > 1 else ""
    if len(full_name) < 2:
        raise AppError("validation.failed", status_code=422, params={"fields": [{"field": "summary", "message": "Decision maker name required."}]})
    await _get_service(request).add_decision_maker(
        actor=ctx,
        lead_id=uid,
        full_name=full_name,
        job_title=activity_type,
        official_email=email,
    )
    return _web_redirect(request, f"/app/ai-sales/{uid}")


@web_router.post("/app/ai-sales/{lead_id}/outreach")
async def send_outreach_from_web(
    lead_id: str,
    request: Request,
    activity_type: str = Form(default="email"),
    summary: str = Form(default=""),
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> Response:
    uid = _parse_uuid(lead_id)
    assert uid is not None
    await _get_service(request).send_outreach(actor=ctx, lead_id=uid, channel=activity_type, body=summary)
    return _web_redirect(request, f"/app/ai-sales/{uid}")


@web_router.get("/app/ai-sales-campaigns/new")
async def campaign_create_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    view = request.app.state.view_registry.require(AI_SALES_CAMPAIGN_FORM_VIEW_ID)
    title = i18n.gettext("ai_sales.campaigns_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/generic_form.html",
        page_title=title,
        active_slug="ai-sales-campaigns",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/ai-sales-campaigns"},
            {"label": i18n.gettext("ui.new_record", locale=locale), "url": "/app/ai-sales-campaigns/new"},
        ],
        extra_context={
            "view": view,
            "form_mode": "create",
            "form_action": "/app/ai-sales-campaigns/new",
            "record": {"name": "", "sector": "construction", "country": "EG", "city": "Cairo", "min_employees": 20, "max_employees": 500},
            "options": {},
        },
    )


@web_router.post("/app/ai-sales-campaigns/new")
async def campaign_create_submit(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> Response:
    form = await request.form()
    name = str(form.get("name") or "").strip()
    if len(name) < 2:
        raise AppError("validation.failed", status_code=422, params={"fields": [{"field": "name", "message": "Campaign name is required."}]})
    camp = await _get_service(request).create_campaign(
        actor=ctx,
        name=name,
        sector=str(form.get("sector") or "construction"),
        country=str(form.get("country") or "EG"),
        city=str(form.get("city") or "Cairo"),
    )
    await _get_service(request).run_campaign_discovery(actor=ctx, campaign_id=UUID(camp["id"]))
    return _web_redirect(request, "/app/ai-sales?view=kanban")


@web_router.api_route("/public/ai-sales/unsubscribe/{token}", methods=["GET", "POST"])
async def public_one_click_unsubscribe(token: str, request: Request) -> Response:
    """RFC 8058 One-Click Unsubscribe endpoint (no login required, HMAC-SHA256 verified)."""
    cfg = request.app.state.settings
    res = await _get_service(request).process_one_click_unsubscribe(token, secret=cfg.jwt_secret)
    if request.method.upper() == "POST" and "text/html" not in (request.headers.get("accept") or "").lower():
        return Response(content='{"unsubscribed":true}', media_type="application/json", status_code=200)
    locale = getattr(request.state, "locale", "ar")
    direction = "rtl" if locale == "ar" else "ltr"
    title = "تم إلغاء الاشتراك بنجاح" if locale == "ar" else "Unsubscribed Successfully"
    body = (
        f"تم تسجيل طلب عدم التواصل للبريد ({res['email']}) بنجاح وبشكل فوري وفق نظام حماية البيانات الشخصية (PDPL). لن تصلك أي رسائل أخرى."
        if locale == "ar"
        else f"Your email ({res['email']}) has been permanently suppressed under PDPL compliance. You will receive no further messages."
    )
    html = (
        f"<!doctype html><html lang='{locale}' dir='{direction}'><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body style='font-family:system-ui,sans-serif;max-width:560px;margin:4rem auto;padding:1.5rem'>"
        f"<div style='border:1px solid #e2e8f0;border-radius:12px;padding:1.5rem'>"
        f"<h1 style='margin-top:0;color:#16a34a'>{title}</h1><p style='line-height:1.7'>{body}</p></div></body></html>"
    )
    return HTMLResponse(content=html, status_code=200)
