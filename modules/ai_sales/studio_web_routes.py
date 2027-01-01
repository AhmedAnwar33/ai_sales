"""Web UI (SSR + HTMX) routes for AI Sales Studio, Settings, Unified Inbox & Lead Actions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from framework.i18n.catalogs import I18nService
from framework.web.routes_web import (
    _redirect_to_login,
    _render_dual_mode,
    _require_web_perm,
    _try_resolve_web_ctx,
)
from modules.ai_sales.adapters import adapter_registry
from modules.ai_sales.brain_service import AISalesBrainService
from modules.ai_sales.engine import SIGNAL_CATALOG
from modules.ai_sales.providers import CAMPAIGN_TEMPLATES
from modules.ai_sales.settings_service import (
    BOOL_FEATURE_FLAG_KEYS,
    DEFAULT_WORKFLOW_CONFIG,
    PROVIDER_SECRET_FIELDS,
)
from modules.ai_sales.studio_api_routes import (
    _get_base,
    _get_settings_service,
    _get_studio,
    _parse_uuid,
)
from modules.ai_sales.studio_service import AISalesStudioService

studio_web_router = APIRouter(include_in_schema=False)


def _extract_workflow_config(form: Any) -> dict[str, Any]:
    return {
        "max_companies": int(form.get("wf_max_companies") or DEFAULT_WORKFLOW_CONFIG["max_companies"]),
        "apify_actor_id": str(form.get("wf_apify_actor_id") or DEFAULT_WORKFLOW_CONFIG["apify_actor_id"]).strip(),
        "scraper_provider": str(form.get("wf_scraper_provider") or DEFAULT_WORKFLOW_CONFIG["scraper_provider"]),
        "max_subpages": int(form.get("wf_max_subpages") or DEFAULT_WORKFLOW_CONFIG["max_subpages"]),
        "enable_wappalyzer": str(form.get("wf_enable_wappalyzer") or "") == "1",
        "enrichment_providers": [str(v) for v in form.getlist("wf_enrichment_providers")] or ["website_published"],
        "email_verifier": str(form.get("wf_email_verifier") or DEFAULT_WORKFLOW_CONFIG["email_verifier"]),
        "zero_fabrication": str(form.get("wf_zero_fabrication") or "") == "1",
        "llm_model": str(form.get("wf_llm_model") or DEFAULT_WORKFLOW_CONFIG["llm_model"]),
        "min_score_threshold": int(form.get("wf_min_score_threshold") or DEFAULT_WORKFLOW_CONFIG["min_score_threshold"]),
        "hybrid_auto_approve_score": int(form.get("wf_hybrid_auto_approve_score") or DEFAULT_WORKFLOW_CONFIG["hybrid_auto_approve_score"]),
        "outreach_channel": str(form.get("wf_outreach_channel") or DEFAULT_WORKFLOW_CONFIG["outreach_channel"]),
        "outreach_dry_run": str(form.get("wf_outreach_dry_run") or "") == "1",
        "use_arabic_rag": str(form.get("wf_use_arabic_rag") or "") == "1",
        "auto_enroll_sequence": str(form.get("wf_auto_enroll_sequence") or "") == "1",
        "crm_provider": str(form.get("wf_crm_provider") or DEFAULT_WORKFLOW_CONFIG["crm_provider"]),
        "create_inbox_handover": str(form.get("wf_create_inbox_handover") or "") == "1",
    }


def _web_redirect(request: Request, target: str) -> Response:
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


@studio_web_router.get("/app/ai-sales-studio")
async def studio_web_page(
    request: Request,
    tab: str = "campaigns",
    open_builder: int = 0,
    edit_campaign: str = "",
    check_domain: str = "",
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    studio = _get_studio(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    summary = await studio.get_studio_summary(ctx.org_id, auth_service=request.app.state.auth_service)
    tenant_settings = await _get_settings_service(request).get_settings(ctx.org_id, request.app.state.auth_service)
    campaigns = await studio.list_campaigns_enriched(ctx.org_id)
    runs = await studio.list_workflow_runs(ctx.org_id)
    sequences = await studio.list_sequences(ctx.org_id)
    editing = next((c for c in campaigns if c["id"] == edit_campaign.strip()), None) if edit_campaign.strip() else None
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
            "open_builder": bool(open_builder) or (editing is not None) or len(campaigns) == 0,
            "editing_campaign": editing,
            "wf_defaults": (editing or {}).get("workflow_config", DEFAULT_WORKFLOW_CONFIG),
            "summary": summary,
            "tenant_settings": tenant_settings,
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
    await _require_web_perm(request, ctx, "ai_sales", "read")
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
    await _require_web_perm(request, ctx, "ai_sales", "write")
    form = await request.form()
    studio = _get_studio(request)
    edit_id = str(form.get("campaign_id") or "").strip()
    wf_cfg = _extract_workflow_config(form)
    common_kwargs: dict[str, Any] = {
        "name": str(form.get("name") or ""),
        "sector": str(form.get("sector") or "construction"),
        "country": str(form.get("country") or "EG"),
        "cities": AISalesStudioService.parse_csv(str(form.get("cities") or "Cairo")),
        "keywords": AISalesStudioService.parse_csv(str(form.get("keywords") or "")),
        "excluded_signals": AISalesStudioService.parse_csv(str(form.get("excluded_signals") or "")),
        "target_roles": AISalesStudioService.parse_csv(str(form.get("target_roles") or "")),
        "intent_phrases": AISalesStudioService.parse_csv(str(form.get("intent_phrases") or "")),
        "required_signals": [str(v) for v in form.getlist("required_signals")],
        "signal_logic": str(form.get("signal_logic") or "OR"),
        "discovery_sources": [str(v) for v in form.getlist("discovery_sources")] or ["osm_overpass", "mena_portals"],
        "autonomy_mode": str(form.get("autonomy_mode") or "copilot"),
        "schedule_interval": str(form.get("schedule_interval") or "manual"),
        "source_website_url": str(form.get("source_website_url") or ""),
        "workflow_config": wf_cfg,
    }
    if edit_id:
        saved = await studio.update_studio_campaign(actor=ctx, campaign_id=_parse_uuid(edit_id), **common_kwargs)
    else:
        saved = await studio.create_studio_campaign(actor=ctx, **common_kwargs)

    if str(form.get("run_now") or "0") == "1":
        await studio.execute_workflow_run(
            actor=ctx,
            campaign_id=UUID(saved["id"]),
            auth_service=request.app.state.auth_service,
            http_transport=getattr(request.app.state, "ai_sales_test_transport", None),
        )
        return _web_redirect(request, "/app/ai-sales-studio?tab=runs")
    return _web_redirect(request, "/app/ai-sales-studio?tab=campaigns")


@studio_web_router.get("/app/ai-sales-settings")
async def ai_sales_settings_web(
    request: Request,
    tab: str = "brain",
    saved: int = 0,
    rag_q: str = "",
    rag_role: str = "member",
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    settings_data = await _get_settings_service(request).get_settings(ctx.org_id, request.app.state.auth_service)
    brain = AISalesBrainService(
        request.app.state.session_factory,
        rag_service=getattr(request.app.state, "rag_service", None),
    )
    docs = await brain.list_company_docs(ctx.org_id)
    pdpl_entries = await brain.list_pdpl_entries(ctx.org_id)
    connectivity = await brain.run_connectivity_check(ctx.org_id, request.app.state.auth_service)
    rag_result = (
        await brain.test_rag_with_role(org_id=ctx.org_id, query=rag_q, test_role=rag_role)
        if rag_q.strip()
        else None
    )
    active_tab = tab if tab in {"brain", "features", "tools"} else "brain"
    base_url = str(request.base_url).rstrip("/")
    title = i18n.gettext("ai_sales.settings_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="ai_sales_settings.html",
        page_title=title,
        active_slug="ai-sales-settings",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/ai-sales-settings"},
        ],
        extra_context={
            "active_tab": active_tab,
            "settings": settings_data,
            "bool_flag_keys": BOOL_FEATURE_FLAG_KEYS,
            "docs": docs,
            "pdpl_entries": pdpl_entries,
            "connectivity": connectivity,
            "rag_q": rag_q.strip(),
            "rag_role": rag_role,
            "rag_result": rag_result,
            "capture_url": f"{base_url}/api/v1/ai-sales/inbound/capture",
            "saved": bool(saved),
        },
    )


@studio_web_router.post("/app/ai-sales-settings")
async def ai_sales_settings_save_web(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    form = await request.form()
    return_tab = str(form.get("return_tab") or "features")
    flags: dict[str, Any] = {fkey: (str(form.get(f"flag_{fkey}") or "") == "1") for fkey in BOOL_FEATURE_FLAG_KEYS}
    flags["feat_autonomy_mode"] = str(form.get("feat_autonomy_mode") or "copilot")

    enabled_ids = {str(v) for v in form.getlist("enabled_adapters")}
    disabled_adapters = [spec.id for spec in adapter_registry.list_all() if spec.id not in enabled_ids]

    provider_keys = {k: str(form.get(f"key_{k}") or "") for k, _ in PROVIDER_SECRET_FIELDS}
    odoo_vals = {
        "base_url": str(form.get("odoo_base_url") or ""),
        "database": str(form.get("odoo_database") or ""),
        "username": str(form.get("odoo_username") or ""),
        "api_key": str(form.get("odoo_api_key") or ""),
    }
    alert_settings = {
        "telegram_chat_id": str(form.get("alert_telegram_chat_id") or "").strip(),
        "generic_webhook_url": str(form.get("alert_webhook_url") or "").strip(),
    }

    await _get_settings_service(request).save_settings(
        actor=ctx,
        auth_service=request.app.state.auth_service,
        flags=flags,
        disabled_adapters=disabled_adapters,
        daily_email_cap=int(str(form.get("daily_email_cap") or 20)),
        warmup_daily_increment=int(str(form.get("warmup_daily_increment") or 0)),
        email_dry_run=str(form.get("email_dry_run") or "") == "1",
        timezone_name=str(form.get("timezone_name") or "Africa/Cairo"),
        sending_start_hour=int(str(form.get("sending_start_hour") or 9)),
        sending_end_hour=int(str(form.get("sending_end_hour") or 17)),
        smtp_port=int(str(form.get("smtp_port") or 587)),
        imap_host=str(form.get("imap_host") or ""),
        imap_port=int(str(form.get("imap_port") or 993)),
        imap_user=str(form.get("imap_user") or ""),
        alert_settings=alert_settings,
        provider_keys=provider_keys,
        odoo_vals=odoo_vals,
    )
    return _web_redirect(request, f"/app/ai-sales-settings?tab={return_tab}&saved=1")


@studio_web_router.post("/app/ai-sales-settings/vault-key")
async def ai_sales_vault_key_save_web(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    form = await request.form()
    secret_field = str(form.get("secret_field") or "").strip()
    if secret_field == "odoo_connection":
        await _get_settings_service(request).save_settings(
            actor=ctx,
            auth_service=request.app.state.auth_service,
            odoo_vals={
                "base_url": str(form.get("odoo_base_url") or ""),
                "database": str(form.get("odoo_database") or ""),
                "username": str(form.get("odoo_username") or ""),
                "api_key": str(form.get("odoo_api_key") or ""),
            },
        )
    elif secret_field:
        await _get_settings_service(request).save_settings(
            actor=ctx,
            auth_service=request.app.state.auth_service,
            provider_keys={secret_field: str(form.get("secret_value") or "")},
        )
    return _web_redirect(request, "/app/ai-sales-settings?tab=tools&saved=1")


@studio_web_router.post("/app/ai-sales-settings/test-adapter/{adapter_id}")
async def ai_sales_test_adapter_web(adapter_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return JSONResponse({"ok": False, "detail": "Unauthorized"}, status_code=401)
    await _require_web_perm(request, ctx, "ai_sales", "read")
    result = await _get_settings_service(request).test_adapter_live(
        org_id=ctx.org_id,
        adapter_id=adapter_id,
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "odoo_test_transport", None),
    )
    return JSONResponse(result)


@studio_web_router.post("/app/ai-sales-studio/templates/{template_id}")
async def studio_template_web(template_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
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
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_studio(request).create_lookalike_campaign(actor=ctx)
    return _web_redirect(request, "/app/ai-sales-studio?tab=campaigns")


@studio_web_router.post("/app/ai-sales-studio/campaigns/{campaign_id}/run")
async def studio_run_campaign_web(campaign_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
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
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_studio(request).create_sequence(actor=ctx, name=name, channel=channel)
    return _web_redirect(request, "/app/ai-sales-studio?tab=sequences")


@studio_web_router.post("/app/ai-sales-studio/sequences/{sequence_id}/enroll")
async def studio_enroll_sequence_web(sequence_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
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
    await _require_web_perm(request, ctx, "ai_sales", "write")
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
    await _require_web_perm(request, ctx, "ai_sales", "handoff")
    await _get_studio(request).push_lead_to_odoo(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "odoo_test_transport", None),
        xmlrpc_executor=getattr(request.app.state, "odoo_test_xmlrpc_executor", None),
    )
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")


@studio_web_router.post("/app/ai-sales/{lead_id}/push-hubspot")
async def lead_push_hubspot_web(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "handoff")
    await _get_studio(request).push_lead_to_hubspot(
        actor=ctx,
        lead_id=_parse_uuid(lead_id),
        auth_service=request.app.state.auth_service,
        transport=getattr(request.app.state, "ai_sales_test_transport", None),
    )
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")


@studio_web_router.post("/app/ai-sales/{lead_id}/handoff")
async def lead_handoff_web(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "handoff")
    await _get_base(request).handoff_to_human(actor=ctx, lead_id=_parse_uuid(lead_id))
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")


@studio_web_router.post("/app/ai-sales/{lead_id}/rescore")
async def lead_rescore_web(lead_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "ai_sales", "write")
    await _get_studio(request).rescore_lead(actor=ctx, lead_id=_parse_uuid(lead_id))
    return _web_redirect(request, f"/app/ai-sales/{lead_id}")
