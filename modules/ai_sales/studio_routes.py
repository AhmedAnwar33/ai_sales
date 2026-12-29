"""REST API & Web UI routes for the 8-Stage AI Sales Studio, Unified Inbox, Sequences & Odoo 19 Push."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.web.auth_deps import require_permission
from framework.web.routes_web import _redirect_to_login, _render_dual_mode, _try_resolve_web_ctx
from modules.ai_sales.engine import SIGNAL_CATALOG
from modules.ai_sales.providers import CAMPAIGN_TEMPLATES
from modules.ai_sales.service import AISalesService
from modules.ai_sales.studio_service import AISalesStudioService

studio_api_router = APIRouter(prefix="/api/v1/ai-sales", tags=["AI Sales Studio"])
studio_web_router = APIRouter(include_in_schema=False)


class StudioCampaignReq(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    sector: str = "construction"
    country: str = "EG"
    cities: list[str] = Field(default_factory=lambda: ["Cairo"])
    keywords: list[str] = Field(default_factory=list)
    excluded_signals: list[str] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    intent_phrases: list[str] = Field(default_factory=list)
    required_signals: list[str] = Field(default_factory=list)
    signal_logic: str = "OR"
    discovery_sources: list[str] = Field(default_factory=lambda: ["osm_overpass", "mena_portals"])
    autonomy_mode: str = "copilot"
    schedule_interval: str = "manual"
    source_website_url: str = ""
    run_now: bool = False


class ImportWebsiteReq(BaseModel):
    website_url: str = Field(min_length=3, max_length=512)


class CreateSequenceReq(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    channel: str = "email"
    campaign_id: str | None = None


def _get_studio(request: Request) -> AISalesStudioService:
    return AISalesStudioService(
        request.app.state.session_factory,
        event_bus=request.app.state.event_bus,
        chatter=getattr(request.app.state, "chatter_service", None),
        sequences=getattr(request.app.state, "sequence_service", None),
        agent_runtime=getattr(request.app.state, "agent_runtime", None),
    )


def _get_base(request: Request) -> AISalesService:
    return AISalesService(
        request.app.state.session_factory,
        event_bus=request.app.state.event_bus,
        chatter=getattr(request.app.state, "chatter_service", None),
        sequences=getattr(request.app.state, "sequence_service", None),
        agent_runtime=getattr(request.app.state, "agent_runtime", None),
    )


def _parse_uuid(raw: str | None) -> UUID:
    try:
        return UUID((raw or "").strip())
    except ValueError as exc:
        raise AppError("ai_sales.invalid_id", status_code=400) from exc


def _web_redirect(request: Request, target: str) -> Response:
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


# =============================================================================
# REST API (/api/v1/ai-sales/studio/* & /leads/{id}/push-odoo)
# =============================================================================


@studio_api_router.get("/studio/summary")
async def studio_summary_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await _get_studio(request).get_studio_summary(ctx.org_id, auth_service=request.app.state.auth_service)


@studio_api_router.post("/studio/campaigns", status_code=201)
async def create_studio_campaign_api(
    req: StudioCampaignReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    studio = _get_studio(request)
    created = await studio.create_studio_campaign(
        actor=ctx,
        name=req.name,
        sector=req.sector,
        country=req.country,
        cities=req.cities,
        keywords=req.keywords,
        excluded_signals=req.excluded_signals,
        target_roles=req.target_roles,
        intent_phrases=req.intent_phrases,
        required_signals=req.required_signals,
        signal_logic=req.signal_logic,
        discovery_sources=req.discovery_sources,
        autonomy_mode=req.autonomy_mode,
        schedule_interval=req.schedule_interval,
        source_website_url=req.source_website_url,
    )
    if req.run_now:
        run = await studio.execute_workflow_run(
            actor=ctx,
            campaign_id=UUID(created["id"]),
            auth_service=request.app.state.auth_service,
            http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
        )
        created["run"] = run
    return created


@studio_api_router.post("/studio/templates/{template_id}", status_code=201)
async def create_from_template_api(
    template_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).create_campaign_from_template(actor=ctx, template_id=template_id)


@studio_api_router.post("/studio/lookalike", status_code=201)
async def create_lookalike_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).create_lookalike_campaign(actor=ctx)


@studio_api_router.post("/studio/campaigns/{campaign_id}/run", status_code=201)
async def run_studio_workflow_api(
    campaign_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).execute_workflow_run(
        actor=ctx,
        campaign_id=_parse_uuid(campaign_id),
        auth_service=request.app.state.auth_service,
        http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )


@studio_api_router.post("/studio/import-website")
async def import_website_api(
    req: ImportWebsiteReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    _ = ctx
    return await AISalesStudioService.import_website_icp(
        req.website_url,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )


@studio_api_router.get("/studio/domain-health")
async def domain_health_api(
    domain: str,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    _ = ctx
    return await AISalesStudioService.check_domain_deliverability(domain)


@studio_api_router.get("/sequences")
async def list_sequences_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return {"sequences": await _get_studio(request).list_sequences(ctx.org_id)}


@studio_api_router.post("/sequences", status_code=201)
async def create_sequence_api(
    req: CreateSequenceReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    cid = _parse_uuid(req.campaign_id) if req.campaign_id else None
    return await _get_studio(request).create_sequence(actor=ctx, name=req.name, channel=req.channel, campaign_id=cid)


@studio_api_router.post("/sequences/{sequence_id}/enroll")
async def enroll_sequence_api(
    sequence_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).enroll_qualified_in_sequence(actor=ctx, sequence_id=_parse_uuid(sequence_id))


@studio_api_router.get("/inbox")
async def list_inbox_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return {"messages": await _get_studio(request).list_inbox_messages(ctx.org_id)}


@studio_api_router.post("/leads/{lead_id}/push-odoo")
async def push_lead_odoo_api(
    lead_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "handoff")),
) -> dict[str, Any]:
    return await _get_studio(request).push_lead_to_odoo(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "odoo_test_transport", None),
        xmlrpc_executor=getattr(request.app.state, "odoo_test_xmlrpc_executor", None),
    )


@studio_api_router.post("/leads/{lead_id}/rescore")
async def rescore_lead_api(
    lead_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).rescore_lead(actor=ctx, lead_id=_parse_uuid(lead_id))


# =============================================================================
# Web UI (/app/ai-sales-studio, /app/ai-sales-inbox, Lead Control Bar Actions)
# =============================================================================


@studio_web_router.get("/app/ai-sales-studio")
async def studio_web_page(
    request: Request,
    tab: str = "campaigns",
    open_builder: int = 0,
    check_domain: str = "",
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    studio = _get_studio(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    summary = await studio.get_studio_summary(ctx.org_id, auth_service=request.app.state.auth_service)
    campaigns = await studio.list_campaigns_enriched(ctx.org_id)
    runs = await studio.list_workflow_runs(ctx.org_id)
    sequences = await studio.list_sequences(ctx.org_id)
    domain_report = (
        await AISalesStudioService.check_domain_deliverability(check_domain) if check_domain.strip() else None
    )
    active_tab = tab if tab in {"campaigns", "runs", "sequences"} else "campaigns"
    title = i18n.gettext("ai_sales.studio_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="ai_sales_studio.html",
        page_title=title,
        active_slug="ai-sales-studio",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/ai-sales-studio"},
        ],
        extra_context={
            "active_tab": active_tab,
            "open_builder": bool(open_builder) or len(campaigns) == 0,
            "summary": summary,
            "campaigns": campaigns,
            "runs": runs,
            "sequences": sequences,
            "templates": CAMPAIGN_TEMPLATES,
            "signal_catalog": SIGNAL_CATALOG,
            "checked_domain": check_domain.strip(),
            "domain_report": domain_report,
        },
    )


@studio_web_router.post("/app/ai-sales-studio/import-website")
async def studio_import_website_web(request: Request, website_url: str = Form("")) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return JSONResponse({"ok": False}, status_code=401)
    result = await AISalesStudioService.import_website_icp(
        website_url,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    return JSONResponse(result)


@studio_web_router.post("/app/ai-sales-studio/campaigns")
async def studio_create_campaign_web(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    form = await request.form()
    studio = _get_studio(request)
    created = await studio.create_studio_campaign(
        actor=ctx,
        name=str(form.get("name") or ""),
        sector=str(form.get("sector") or "construction"),
        country=str(form.get("country") or "EG"),
        cities=AISalesStudioService.parse_csv(str(form.get("cities") or "Cairo")),
        keywords=AISalesStudioService.parse_csv(str(form.get("keywords") or "")),
        excluded_signals=AISalesStudioService.parse_csv(str(form.get("excluded_signals") or "")),
        target_roles=AISalesStudioService.parse_csv(str(form.get("target_roles") or "")),
        intent_phrases=AISalesStudioService.parse_csv(str(form.get("intent_phrases") or "")),
        required_signals=[str(v) for v in form.getlist("required_signals")],
        signal_logic=str(form.get("signal_logic") or "OR"),
        discovery_sources=[str(v) for v in form.getlist("discovery_sources")] or ["osm_overpass", "mena_portals"],
        autonomy_mode=str(form.get("autonomy_mode") or "copilot"),
        schedule_interval=str(form.get("schedule_interval") or "manual"),
        source_website_url=str(form.get("source_website_url") or ""),
    )
    if str(form.get("run_now") or "0") == "1":
        await studio.execute_workflow_run(
            actor=ctx,
            campaign_id=UUID(created["id"]),
            auth_service=request.app.state.auth_service,
            http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
        )
        return _web_redirect(request, "/app/ai-sales-studio?tab=runs")
    return _web_redirect(request, "/app/ai-sales-studio?tab=campaigns")


@studio_web_router.post("/app/ai-sales-studio/templates/{template_id}")
async def studio_template_web(template_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    studio = _get_studio(request)
    created = await studio.create_campaign_from_template(actor=ctx, template_id=template_id)
    await studio.execute_workflow_run(
        actor=ctx,
        campaign_id=UUID(created["id"]),
        auth_service=request.app.state.auth_service,
        http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    return _web_redirect(request, "/app/ai-sales-studio?tab=runs")


@studio_web_router.post("/app/ai-sales-studio/lookalike")
async def studio_lookalike_web(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_studio(request).create_lookalike_campaign(actor=ctx)
    return _web_redirect(request, "/app/ai-sales-studio?tab=campaigns")


@studio_web_router.post("/app/ai-sales-studio/campaigns/{campaign_id}/run")
async def studio_run_campaign_web(campaign_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_studio(request).execute_workflow_run(
        actor=ctx,
        campaign_id=_parse_uuid(campaign_id),
        auth_service=request.app.state.auth_service,
        http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    return _web_redirect(request, "/app/ai-sales-studio?tab=runs")


@studio_web_router.post("/app/ai-sales-studio/sequences")
async def studio_create_sequence_web(
    request: Request,
    name: str = Form(""),
    channel: str = Form("email"),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_studio(request).create_sequence(actor=ctx, name=name, channel=channel)
    return _web_redirect(request, "/app/ai-sales-studio?tab=sequences")


@studio_web_router.post("/app/ai-sales-studio/sequences/{sequence_id}/enroll")
async def studio_enroll_sequence_web(sequence_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_studio(request).enroll_qualified_in_sequence(actor=ctx, sequence_id=_parse_uuid(sequence_id))
    return _web_redirect(request, "/app/ai-sales-studio?tab=sequences")


@studio_web_router.get("/app/ai-sales-inbox")
async def inbox_web_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    studio = _get_studio(request)
    base = _get_base(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    messages = await studio.list_inbox_messages(ctx.org_id)
    leads = await base.list_leads(ctx.org_id, actor=ctx)
    title = i18n.gettext("ai_sales.inbox_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="ai_sales_inbox.html",
        page_title=title,
        active_slug="ai-sales-inbox",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/ai-sales-inbox"},
        ],
        extra_context={"messages": messages, "leads": leads},
    )


@studio_web_router.post("/app/ai-sales-inbox/reply")
async def inbox_process_reply_web(
    request: Request,
    lead_id: str = Form(""),
    channel: str = Form("email"),
    body: str = Form(""),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_base(request).process_inbound_reply(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        body=body,
        channel=channel,
    )
    return _web_redirect(request, "/app/ai-sales-inbox")


@studio_web_router.post("/app/ai-sales/{lead_id}/push-odoo")
async def lead_push_odoo_web(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_studio(request).push_lead_to_odoo(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "odoo_test_transport", None),
        xmlrpc_executor=getattr(request.app.state, "odoo_test_xmlrpc_executor", None),
    )
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")


@studio_web_router.post("/app/ai-sales/{lead_id}/handoff")
async def lead_handoff_web(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_base(request).handoff_to_human(actor=ctx, lead_id=_parse_uuid(lead_id))
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")


@studio_web_router.post("/app/ai-sales/{lead_id}/rescore")
async def lead_rescore_web(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _get_studio(request).rescore_lead(actor=ctx, lead_id=_parse_uuid(lead_id))
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")
