"""REST API routes & shared helpers for the AI Sales Studio, Sequences, Inbox, CRM Sync & Workers."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.web.auth_deps import require_permission
from modules.ai_sales.brain_service import AISalesBrainService
from modules.ai_sales.preflight import get_campaign_roi, run_campaign_preflight
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.ai_sales.studio_service import AISalesStudioService
from modules.ai_sales.workers import (
    AISalesAlertDispatcher,
    AISalesCampaignSchedulerBridge,
    AISalesImapPollerWorker,
    AISalesSequenceDripWorker,
    AISalesWhatsAppWebhookHandler,
)

studio_api_router = APIRouter(prefix="/api/v1/ai-sales", tags=["AI Sales Studio"])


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
    workflow_config: dict[str, Any] = Field(default_factory=dict)
    run_now: bool = False


class ImportWebsiteReq(BaseModel):
    website_url: str = Field(min_length=3, max_length=512)


class CreateSequenceReq(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    channel: str = "email"
    campaign_id: str | None = None


class UpdateSettingsReq(BaseModel):
    flags: dict[str, Any] = Field(default_factory=dict)
    disabled_adapters: list[str] = Field(default_factory=list)
    daily_email_cap: int = 20
    warmup_daily_increment: int | None = None
    email_dry_run: bool = True
    timezone_name: str = "Africa/Cairo"
    sending_start_hour: int | None = None
    sending_end_hour: int | None = None
    smtp_port: int | None = None
    imap_host: str | None = None
    imap_port: int | None = None
    imap_user: str | None = None
    company_profile: dict[str, Any] | None = None
    alert_settings: dict[str, Any] | None = None
    provider_keys: dict[str, str] = Field(default_factory=dict)
    odoo: dict[str, str] = Field(default_factory=dict)


def _get_settings_service(request: Request) -> AISalesSettingsService:
    return AISalesSettingsService(request.app.state.session_factory)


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
        auth_service=getattr(request.app.state, "auth_service", None),
        llm_gateway=getattr(request.app.state, "llm_gateway", None),
        rag_service=getattr(request.app.state, "rag_service", None),
        smtp_factory=getattr(request.app.state, "ai_sales_test_smtp_factory", None),
        http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )


def _parse_uuid(raw: str | None) -> UUID:
    try:
        return UUID((raw or "").strip())
    except ValueError as exc:
        raise AppError("ai_sales.invalid_id", status_code=400) from exc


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
        workflow_config=req.workflow_config or None,
    )
    scheduler = getattr(request.app.state, "scheduler_service", None)
    if scheduler is not None and req.schedule_interval in {"daily", "weekly"}:
        bridge = AISalesCampaignSchedulerBridge(request.app.state.session_factory, scheduler=scheduler)
        created["scheduled_job"] = await bridge.sync_campaign_schedule(
            org_id=ctx.org_id,
            campaign_id=UUID(created["id"]),
            campaign_name=created["name"],
            schedule_interval=req.schedule_interval,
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


@studio_api_router.get("/campaigns/{campaign_id}/preflight")
async def campaign_preflight_api(
    campaign_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await run_campaign_preflight(
        request.app.state.session_factory,
        org_id=ctx.org_id,
        campaign_id=_parse_uuid(campaign_id),
        auth_service=request.app.state.auth_service,
        dns_lookup_fn=getattr(request.app.state, "ai_sales_test_dns_lookup", None),
    )


@studio_api_router.get("/campaigns/{campaign_id}/roi")
async def campaign_roi_api(
    campaign_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await get_campaign_roi(
        request.app.state.session_factory,
        org_id=ctx.org_id,
        campaign_id=_parse_uuid(campaign_id),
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


@studio_api_router.post("/odoo/sync-back")
async def sync_leads_from_odoo_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).sync_leads_from_odoo(
        actor=ctx,
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "odoo_test_transport", None),
        xmlrpc_executor=getattr(request.app.state, "odoo_test_xmlrpc_executor", None),
    )


@studio_api_router.post("/leads/{lead_id}/push-hubspot")
async def push_lead_hubspot_api(
    lead_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "handoff")),
) -> dict[str, Any]:
    return await _get_studio(request).push_lead_to_hubspot(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )


@studio_api_router.get("/usage")
async def tenant_usage_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    brain = AISalesBrainService(
        request.app.state.session_factory,
        rag_service=getattr(request.app.state, "rag_service", None),
        auth_service=request.app.state.auth_service,
    )
    return await brain.get_tenant_usage_summary(ctx.org_id, auth_service=request.app.state.auth_service)


@studio_api_router.get("/webhooks/whatsapp/{org_slug}")
async def whatsapp_webhook_verify_api(
    org_slug: str,
    request: Request,
    hub_mode: str = Query(default="", alias="hub.mode"),
    hub_verify_token: str = Query(default="", alias="hub.verify_token"),
    hub_challenge: str = Query(default="", alias="hub.challenge"),
) -> PlainTextResponse:
    handler = AISalesWhatsAppWebhookHandler(
        request.app.state.session_factory,
        sales_service=_get_base(request),
        auth_service=request.app.state.auth_service,
    )
    challenge = await handler.verify_challenge(
        org_slug=org_slug, mode=hub_mode, verify_token=hub_verify_token, challenge=hub_challenge
    )
    return PlainTextResponse(content=challenge, status_code=200)


@studio_api_router.post("/webhooks/whatsapp/{org_slug}")
async def whatsapp_webhook_inbound_api(
    org_slug: str,
    request: Request,
) -> dict[str, Any]:
    raw_body = await request.body()
    sig = request.headers.get("X-Hub-Signature-256", "")
    alerts = AISalesAlertDispatcher(
        request.app.state.session_factory,
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    handler = AISalesWhatsAppWebhookHandler(
        request.app.state.session_factory,
        sales_service=_get_base(request),
        auth_service=request.app.state.auth_service,
        alert_dispatcher=alerts,
    )
    return await handler.handle_inbound_webhook(
        org_slug=org_slug, raw_body=raw_body, signature_header=sig
    )


@studio_api_router.get("/settings")
async def get_settings_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    return await _get_settings_service(request).get_settings(ctx.org_id, request.app.state.auth_service)


@studio_api_router.put("/settings")
async def update_settings_api(
    req: UpdateSettingsReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_settings_service(request).save_settings(
        actor=ctx,
        auth_service=request.app.state.auth_service,
        flags=req.flags,
        disabled_adapters=req.disabled_adapters,
        daily_email_cap=req.daily_email_cap,
        warmup_daily_increment=req.warmup_daily_increment,
        email_dry_run=req.email_dry_run,
        timezone_name=req.timezone_name,
        sending_start_hour=req.sending_start_hour,
        sending_end_hour=req.sending_end_hour,
        smtp_port=req.smtp_port,
        imap_host=req.imap_host,
        imap_port=req.imap_port,
        imap_user=req.imap_user,
        company_profile=req.company_profile,
        alert_settings=req.alert_settings,
        provider_keys=req.provider_keys,
        odoo_vals=req.odoo,
    )


@studio_api_router.post("/settings/test-adapter/{adapter_id}")
async def test_adapter_api(
    adapter_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "read")),
) -> dict[str, Any]:
    transport = getattr(request.app.state, "ai_sales_test_transport", None) or getattr(
        request.app.state, "odoo_test_transport", None
    )
    return await _get_settings_service(request).test_adapter_live(
        org_id=ctx.org_id,
        adapter_id=adapter_id,
        auth_service=request.app.state.auth_service,
        transport=transport,
    )


@studio_api_router.post("/leads/{lead_id}/rescore")
async def rescore_lead_api(
    lead_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    return await _get_studio(request).rescore_lead(actor=ctx, lead_id=_parse_uuid(lead_id))


@studio_api_router.post("/workers/provision-jobs", status_code=201)
async def provision_worker_jobs_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    bridge = AISalesCampaignSchedulerBridge(
        request.app.state.session_factory,
        scheduler=request.app.state.scheduler_service,
    )
    jobs = await bridge.provision_default_workers(ctx.org_id)
    return {"created_jobs": jobs}


@studio_api_router.post("/workers/run-imap")
async def run_imap_worker_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    alerts = AISalesAlertDispatcher(
        request.app.state.session_factory,
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    worker = AISalesImapPollerWorker(
        request.app.state.session_factory,
        sales_service=_get_base(request),
        auth_service=request.app.state.auth_service,
        alert_dispatcher=alerts,
        imap_factory=getattr(request.app.state, "ai_sales_test_imap_factory", None),
    )
    return await worker.poll_org_inbox(org_id=ctx.org_id, actor_id=ctx.user_id)


@studio_api_router.post("/workers/run-drip")
async def run_drip_worker_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("ai_sales", "write")),
) -> dict[str, Any]:
    worker = AISalesSequenceDripWorker(
        request.app.state.session_factory,
        sales_service=_get_base(request),
    )
    return await worker.run_org_drip(org_id=ctx.org_id, actor_id=ctx.user_id)
