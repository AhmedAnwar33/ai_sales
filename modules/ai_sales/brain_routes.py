"""Routes for Executive Cockpit Dashboard, Unified Approvals Center, Company Brain, RAG Docs DB & PDPL."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.web.auth_deps import require_permission
from framework.web.routes_web import (
    _redirect_to_login,
    _render_dual_mode,
    _require_web_perm,
    _try_resolve_web_ctx,
)
from modules.ai_sales.brain_service import AISalesBrainService

brain_api_router = APIRouter(prefix="/api/v1/ai-sales", tags=["AI Sales Brain & Cockpit"])
brain_web_router = APIRouter(include_in_schema=False)


class AddDocReq(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    content: str = Field(min_length=5)
    sector: str = ""
    visibility: str = "team"  # team | admin_only


class TestRagReq(BaseModel):
    query: str = Field(min_length=2)
    test_role: str = "member"


class UpsertPdplReq(BaseModel):
    contact_identifier: str = Field(min_length=3, max_length=255)
    channel: str = "email"
    status: str = "suppressed"
    reason: str = ""


class DecideApprovalReq(BaseModel):
    decision: str  # approved | deferred | rejected
    note: str = ""
    mode: str = "approve_and_send"  # approve_and_send | approve_draft


class BulkDecideApprovalReq(BaseModel):
    lead_ids: list[str] = Field(min_length=1, max_length=100)
    decision: str  # approved | deferred | rejected
    note: str = ""
    mode: str = "approve_and_send"


class CaptureLeadReq(BaseModel):
    company_name: str = Field(min_length=2, max_length=180)
    contact_email: str = ""
    contact_name: str = ""
    message: str = ""
    sector: str = "construction"
    country: str = "EG"


def _get_brain(request: Request) -> AISalesBrainService:
    return AISalesBrainService(
        request.app.state.session_factory,
        rag_service=getattr(request.app.state, "rag_service", None),
        event_bus=request.app.state.event_bus,
        chatter=getattr(request.app.state, "chatter_service", None),
        sequences=getattr(request.app.state, "sequence_service", None),
        auth_service=getattr(request.app.state, "auth_service", None),
        llm_gateway=getattr(request.app.state, "llm_gateway", None),
        smtp_factory=getattr(request.app.state, "ai_sales_test_smtp_factory", None),
        http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )


def _parse_uuid(raw: str) -> UUID:
    try:
        return UUID(raw.strip())
    except ValueError as exc:
        raise AppError("ai_sales.invalid_id", status_code=400) from exc


def _web_redirect(request: Request, target: str) -> Response:
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


# =============================================================================
# REST API
# =============================================================================


@brain_api_router.get("/dashboard")
async def dashboard_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await _get_brain(request).get_executive_dashboard(ctx.org_id)


@brain_api_router.get("/knowledge")
async def list_knowledge_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return {"documents": await _get_brain(request).list_company_docs(ctx.org_id)}


@brain_api_router.post("/knowledge", status_code=201)
async def add_knowledge_api(
    req: AddDocReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_brain(request).add_company_doc(actor=ctx, **req.model_dump())


@brain_api_router.delete("/knowledge/{document_id}")
async def delete_knowledge_api(
    document_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    deleted = await _get_brain(request).delete_company_doc(actor=ctx, document_id=_parse_uuid(document_id))
    return {"deleted": deleted}


@brain_api_router.post("/knowledge/test")
async def test_knowledge_api(
    req: TestRagReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await _get_brain(request).test_rag_with_role(org_id=ctx.org_id, query=req.query, test_role=req.test_role)


@brain_api_router.get("/pdpl")
async def list_pdpl_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return {"entries": await _get_brain(request).list_pdpl_entries(ctx.org_id)}


@brain_api_router.post("/pdpl", status_code=201)
async def upsert_pdpl_api(
    req: UpsertPdplReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_brain(request).upsert_pdpl_entry(actor=ctx, **req.model_dump())


@brain_api_router.get("/approvals")
async def list_approvals_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await _get_brain(request).list_approvals(ctx.org_id)


@brain_api_router.post("/approvals/bulk-decide")
async def bulk_decide_approvals_api(
    req: BulkDecideApprovalReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "handoff")),
) -> dict[str, Any]:
    parsed_ids = [_parse_uuid(raw) for raw in req.lead_ids]
    return await _get_brain(request).bulk_decide_approvals(
        actor=ctx,
        lead_ids=parsed_ids,
        decision=req.decision,
        note=req.note,
        mode=req.mode,
    )


@brain_api_router.post("/approvals/{lead_id}/decide")
async def decide_approval_api(
    lead_id: str,
    req: DecideApprovalReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "handoff")),
) -> dict[str, Any]:
    return await _get_brain(request).decide_approval(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        decision=req.decision,
        note=req.note,
        mode=req.mode,
    )


@brain_api_router.get("/connectivity")
async def connectivity_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await _get_brain(request).run_connectivity_check(ctx.org_id, request.app.state.auth_service)


@brain_api_router.post("/inbound/capture", status_code=201)
async def capture_inbound_api(
    req: CaptureLeadReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_brain(request).capture_website_lead(actor=ctx, **req.model_dump())


# =============================================================================
# Web UI (/app/ai-sales-dashboard, /app/ai-sales-approvals, Brain & PDPL Actions)
# =============================================================================


@brain_web_router.get("/app/ai-sales-dashboard")
async def dashboard_web_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    dash = await _get_brain(request).get_executive_dashboard(ctx.org_id)
    title = i18n.gettext("ai_sales.dashboard_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="ai_sales_dashboard.html",
        page_title=title,
        active_slug="ai-sales-dashboard",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/ai-sales-dashboard"},
        ],
        extra_context={"dash": dash},
    )


@brain_web_router.get("/app/ai-sales-approvals")
async def approvals_web_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    data = await _get_brain(request).list_approvals(ctx.org_id)
    title = i18n.gettext("ai_sales.approvals_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="ai_sales_approvals.html",
        page_title=title,
        active_slug="ai-sales-approvals",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/ai-sales-approvals"},
        ],
        extra_context={"pending": data["pending"], "stats": data["stats"]},
    )


@brain_web_router.post("/app/ai-sales-approvals/bulk")
async def approvals_bulk_decide_web(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "handoff")
    form = await request.form()
    raw_ids = [str(v) for v in form.getlist("lead_ids") if str(v).strip()]
    if raw_ids:
        await _get_brain(request).bulk_decide_approvals(
            actor=ctx,
            lead_ids=[_parse_uuid(rid) for rid in raw_ids],
            decision=str(form.get("decision") or "approved"),
            note=str(form.get("note") or ""),
            mode=str(form.get("mode") or "approve_and_send"),
        )
    return _web_redirect(request, "/app/ai-sales-approvals")


@brain_web_router.post("/app/ai-sales-approvals/{lead_id}/decide")
async def approvals_decide_web(
    lead_id: str,
    request: Request,
    decision: str = Form("approved"),
    note: str = Form(""),
    mode: str = Form("approve_and_send"),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "handoff")
    await _get_brain(request).decide_approval(
        actor=ctx, lead_id=_parse_uuid(lead_id), decision=decision, note=note, mode=mode
    )
    return _web_redirect(request, "/app/ai-sales-approvals")


@brain_web_router.post("/app/ai-sales-settings/company-profile")
async def settings_company_profile_web(request: Request, website_url: str = Form("")) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_brain(request).analyze_and_save_company_website(
        actor=ctx,
        auth_service=request.app.state.auth_service,
        website_url=website_url,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    return _web_redirect(request, "/app/ai-sales-settings?tab=brain&saved=1")


@brain_web_router.post("/app/ai-sales-settings/docs")
async def settings_add_doc_web(
    request: Request,
    title: str = Form(""),
    sector: str = Form(""),
    visibility: str = Form("team"),
    content: str = Form(""),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_brain(request).add_company_doc(
        actor=ctx, title=title, content=content, sector=sector, visibility=visibility
    )
    return _web_redirect(request, "/app/ai-sales-settings?tab=brain&saved=1")


@brain_web_router.post("/app/ai-sales-settings/docs/{document_id}/delete")
async def settings_delete_doc_web(document_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_brain(request).delete_company_doc(actor=ctx, document_id=_parse_uuid(document_id))
    return _web_redirect(request, "/app/ai-sales-settings?tab=brain")


@brain_web_router.post("/app/ai-sales-settings/pdpl")
async def settings_add_pdpl_web(
    request: Request,
    contact_identifier: str = Form(""),
    channel: str = Form("email"),
    status: str = Form("suppressed"),
    reason: str = Form(""),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_brain(request).upsert_pdpl_entry(
        actor=ctx, contact_identifier=contact_identifier, channel=channel, status=status, reason=reason
    )
    return _web_redirect(request, "/app/ai-sales-settings?tab=brain&saved=1")


@brain_web_router.post("/app/ai-sales-settings/pdpl/{entry_id}/delete")
async def settings_delete_pdpl_web(entry_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_brain(request).delete_pdpl_entry(actor=ctx, entry_id=_parse_uuid(entry_id))
    return _web_redirect(request, "/app/ai-sales-settings?tab=brain")
