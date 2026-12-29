from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from framework.ai.automation import AutomationEngine, SchedulerService
from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.chatter import ChatterService
from framework.web.auth_deps import require_permission
from framework.web.routes_web import (
    _redirect_to_login,
    _render_dual_mode,
    _try_resolve_web_ctx,
    sanitize_next_url,
)

router = APIRouter()


class PostChatterReq(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    message_type: str = Field(default="comment", max_length=32)


class CreateRuleReq(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    description: str = ""
    trigger_event: str = Field(min_length=1, max_length=120)
    condition: dict[str, Any] = Field(default_factory=dict)
    action_type: str = Field(default="run_agent", max_length=32)
    action_config: dict[str, Any] = Field(default_factory=dict)
    priority: int = 10
    is_active: bool = True


class CreateJobReq(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    description: str = ""
    schedule_type: str = Field(default="interval", max_length=32)
    interval_seconds: int = Field(default=300, ge=10)
    cron_expr: str = ""
    action_type: str = Field(default="run_agent", max_length=32)
    action_config: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


def _parse_uuid(raw: str) -> UUID:
    try:
        return UUID(raw.strip())
    except ValueError as exc:
        raise AppError("validation.invalid_uuid", status_code=400) from exc


def _parse_json_dict(raw: str, field_name: str) -> dict[str, Any]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return {}
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": field_name, "message": f"JSON غير صالح في {field_name} / Invalid JSON"}]},
        ) from exc
    if not isinstance(parsed, dict):
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": field_name, "message": f"يجب أن يكون {field_name} كائن JSON"}]},
        )
    return parsed


def _redirect_response(request: Request, target: str) -> Response:
    safe_target = sanitize_next_url(target, default="/app")
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": safe_target})
    return RedirectResponse(url=safe_target, status_code=303)


# =============================================================================
# REST API: Unified Chatter, Event Automation Rules & Scheduled Jobs
# =============================================================================


@router.get("/api/v1/chatter/{model_name}/{record_id}", tags=["Chatter"])
async def list_chatter_api(
    model_name: str,
    record_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("chatter", "read")),
) -> dict[str, Any]:
    chatter: ChatterService = request.app.state.chatter_service
    msgs = await chatter.list_messages(org_id=ctx.org_id, model_name=model_name, record_id=record_id)
    return {"messages": msgs}


@router.post("/api/v1/chatter/{model_name}/{record_id}", status_code=201, tags=["Chatter"])
async def post_chatter_api(
    model_name: str,
    record_id: str,
    req: PostChatterReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("chatter", "write")),
) -> dict[str, Any]:
    chatter: ChatterService = request.app.state.chatter_service
    return await chatter.post_message(
        org_id=ctx.org_id,
        model_name=model_name,
        record_id=record_id,
        body=req.body,
        message_type=req.message_type,
        author_id=ctx.user_id,
        author_name=f"User ({ctx.role})",
    )


@router.get("/api/v1/automations", tags=["Automations"])
async def list_automations_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "read")),
) -> dict[str, Any]:
    engine: AutomationEngine = request.app.state.automation_engine
    return {"rules": await engine.list_rules(ctx.org_id)}


@router.post("/api/v1/automations", status_code=201, tags=["Automations"])
async def create_automation_api(
    req: CreateRuleReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> dict[str, Any]:
    engine: AutomationEngine = request.app.state.automation_engine
    return await engine.create_rule(
        org_id=ctx.org_id,
        name=req.name,
        description=req.description,
        trigger_event=req.trigger_event,
        condition=req.condition,
        action_type=req.action_type,
        action_config=req.action_config,
        priority=req.priority,
        is_active=req.is_active,
    )


@router.get("/api/v1/automations/runs", tags=["Automations"])
async def list_automation_runs_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "read")),
) -> dict[str, Any]:
    engine: AutomationEngine = request.app.state.automation_engine
    return {"runs": await engine.list_runs(ctx.org_id)}


@router.post("/api/v1/automations/{rule_id}/toggle", tags=["Automations"])
async def toggle_automation_api(
    rule_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> dict[str, Any]:
    engine: AutomationEngine = request.app.state.automation_engine
    return await engine.toggle_rule(ctx.org_id, _parse_uuid(rule_id))


@router.delete("/api/v1/automations/{rule_id}", tags=["Automations"])
async def delete_automation_api(
    rule_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> dict[str, str]:
    engine: AutomationEngine = request.app.state.automation_engine
    await engine.delete_rule(ctx.org_id, _parse_uuid(rule_id))
    return {"status": "deleted"}


@router.get("/api/v1/jobs", tags=["Scheduled Jobs"])
async def list_jobs_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "read")),
) -> dict[str, Any]:
    scheduler: SchedulerService = request.app.state.scheduler_service
    return {"jobs": await scheduler.list_jobs(ctx.org_id)}


@router.post("/api/v1/jobs", status_code=201, tags=["Scheduled Jobs"])
async def create_job_api(
    req: CreateJobReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> dict[str, Any]:
    scheduler: SchedulerService = request.app.state.scheduler_service
    return await scheduler.create_job(
        org_id=ctx.org_id,
        name=req.name,
        description=req.description,
        schedule_type=req.schedule_type,
        interval_seconds=req.interval_seconds,
        cron_expr=req.cron_expr,
        action_type=req.action_type,
        action_config=req.action_config,
        is_active=req.is_active,
    )


@router.post("/api/v1/jobs/{job_id}/run-now", tags=["Scheduled Jobs"])
async def run_job_now_api(
    job_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> dict[str, Any]:
    scheduler: SchedulerService = request.app.state.scheduler_service
    return await scheduler.run_job_now(org_id=ctx.org_id, job_id=_parse_uuid(job_id), actor_id=ctx.user_id)


@router.post("/api/v1/jobs/{job_id}/toggle", tags=["Scheduled Jobs"])
async def toggle_job_api(
    job_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> dict[str, Any]:
    scheduler: SchedulerService = request.app.state.scheduler_service
    return await scheduler.toggle_job(ctx.org_id, _parse_uuid(job_id))


# =============================================================================
# Web UI: Unified Chatter Post + /app/automations + /app/jobs
# =============================================================================


@router.post("/app/chatter/{model_name}/{record_id}", include_in_schema=False)
async def post_chatter_web(
    model_name: str,
    record_id: str,
    request: Request,
    body: str = Form(default=""),
    next_url: str = Form(default="/app"),
    ctx: OrgContext = Depends(require_permission("chatter", "write")),
) -> Response:
    if len(body.strip()) < 1:
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": "body", "message": "يرجى كتابة ملاحظة أولاً / Note cannot be empty."}]},
        )
    chatter: ChatterService = request.app.state.chatter_service
    await chatter.post_message(
        org_id=ctx.org_id,
        model_name=model_name,
        record_id=record_id,
        body=body,
        message_type="comment",
        author_id=ctx.user_id,
        author_name=f"User ({ctx.role})",
    )
    return _redirect_response(request, next_url)


@router.get("/app/automations", include_in_schema=False)
async def automations_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    engine: AutomationEngine = request.app.state.automation_engine
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    rules = await engine.list_rules(ctx.org_id)
    runs = await engine.list_runs(ctx.org_id, limit=25)
    title = "قواعد الأتمتة" if locale == "ar" else "Automation Rules"
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/automations.html",
        page_title=title,
        active_slug="automations",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/automations"},
        ],
        extra_context={"rules": rules, "runs": runs},
    )


@router.post("/app/automations/new", include_in_schema=False)
async def create_automation_web(
    request: Request,
    name: str = Form(default=""),
    trigger_event: str = Form(default="contacts.stage_changed"),
    condition_json: str = Form(default="{}"),
    action_type: str = Form(default="run_agent"),
    action_config_json: str = Form(default="{}"),
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> Response:
    if len(name.strip()) < 2:
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": "name", "message": "اسم القاعدة مطلوب / Rule name is required."}]},
        )
    cond = _parse_json_dict(condition_json, "condition_json")
    cfg = _parse_json_dict(action_config_json, "action_config_json")
    engine: AutomationEngine = request.app.state.automation_engine
    await engine.create_rule(
        org_id=ctx.org_id,
        name=name,
        trigger_event=trigger_event,
        condition=cond,
        action_type=action_type,
        action_config=cfg,
    )
    return _redirect_response(request, "/app/automations")


@router.post("/app/automations/{rule_id}/toggle", include_in_schema=False)
async def toggle_automation_web(
    rule_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> Response:
    engine: AutomationEngine = request.app.state.automation_engine
    await engine.toggle_rule(ctx.org_id, _parse_uuid(rule_id))
    return _redirect_response(request, "/app/automations")


@router.post("/app/automations/{rule_id}/delete", include_in_schema=False)
async def delete_automation_web(
    rule_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> Response:
    engine: AutomationEngine = request.app.state.automation_engine
    await engine.delete_rule(ctx.org_id, _parse_uuid(rule_id))
    return _redirect_response(request, "/app/automations")


@router.get("/app/jobs", include_in_schema=False)
async def jobs_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    scheduler: SchedulerService = request.app.state.scheduler_service
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    jobs = await scheduler.list_jobs(ctx.org_id)
    title = "المهام المجدولة" if locale == "ar" else "Scheduled Jobs"
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/scheduled_jobs.html",
        page_title=title,
        active_slug="jobs",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/jobs"},
        ],
        extra_context={"jobs": jobs},
    )


@router.post("/app/jobs/new", include_in_schema=False)
async def create_job_web(
    request: Request,
    name: str = Form(default=""),
    schedule_type: str = Form(default="interval"),
    interval_seconds: int = Form(default=300),
    cron_expr: str = Form(default=""),
    action_type: str = Form(default="run_agent"),
    action_config_json: str = Form(default="{}"),
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> Response:
    if len(name.strip()) < 2:
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": "name", "message": "اسم المهمة مطلوب / Job name is required."}]},
        )
    cfg = _parse_json_dict(action_config_json, "action_config_json")
    scheduler: SchedulerService = request.app.state.scheduler_service
    await scheduler.create_job(
        org_id=ctx.org_id,
        name=name,
        schedule_type=schedule_type,
        interval_seconds=interval_seconds,
        cron_expr=cron_expr,
        action_type=action_type,
        action_config=cfg,
    )
    return _redirect_response(request, "/app/jobs")


@router.post("/app/jobs/{job_id}/run-now", include_in_schema=False)
async def run_job_now_web(
    job_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> Response:
    scheduler: SchedulerService = request.app.state.scheduler_service
    await scheduler.run_job_now(org_id=ctx.org_id, job_id=_parse_uuid(job_id), actor_id=ctx.user_id)
    return _redirect_response(request, "/app/jobs")


@router.post("/app/jobs/{job_id}/toggle", include_in_schema=False)
async def toggle_job_web(
    job_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> Response:
    scheduler: SchedulerService = request.app.state.scheduler_service
    await scheduler.toggle_job(ctx.org_id, _parse_uuid(job_id))
    return _redirect_response(request, "/app/jobs")


@router.post("/app/jobs/{job_id}/delete", include_in_schema=False)
async def delete_job_web(
    job_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("jobs", "write")),
) -> Response:
    scheduler: SchedulerService = request.app.state.scheduler_service
    await scheduler.delete_job(ctx.org_id, _parse_uuid(job_id))
    return _redirect_response(request, "/app/jobs")


# =============================================================================
# P2: Smart Sequences, Saved Favorite Searches & Transactional Email Renderer
# =============================================================================


class RenderEmailReq(BaseModel):
    subject: str = Field(min_length=2, max_length=200)
    recipient_name: str = Field(min_length=1, max_length=160)
    message_body: str = Field(min_length=1, max_length=4000)
    reference_code: str = ""
    locale: str = "ar"


@router.get("/api/v1/sequences", tags=["Sequences"])
async def list_sequences_api(
    request: Request,
    ctx: OrgContext = Depends(require_permission("automations", "read")),
) -> dict[str, Any]:
    return {"sequences": await request.app.state.sequence_service.list_sequences(ctx.org_id)}


@router.post("/api/v1/sequences/{code}/next", tags=["Sequences"])
async def next_sequence_api(
    code: str,
    request: Request,
    prefix: str = "DOC/",
    ctx: OrgContext = Depends(require_permission("automations", "write")),
) -> dict[str, str]:
    value = await request.app.state.sequence_service.next_code(ctx.org_id, code, default_prefix=prefix)
    return {"code": code, "value": value}


@router.post("/api/v1/documents/render-email", tags=["Documents"])
async def render_email_api(
    req: RenderEmailReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("chatter", "read")),
) -> dict[str, str]:
    rendered: dict[str, str] = request.app.state.document_service.render_email(
        "emails/contact_welcome.html",
        subject=req.subject,
        context={
            "locale": req.locale,
            "recipient_name": req.recipient_name,
            "message_body": req.message_body,
            "reference_code": req.reference_code,
        },
    )
    return rendered


@router.post("/app/saved-filters", include_in_schema=False)
async def save_favorite_filter_web(
    request: Request,
    action_id: str = Form(...),
    name: str = Form(...),
    q: str = Form(default=""),
    stage: str = Form(default=""),
    group_by: str = Form(default=""),
    mine: str = Form(default=""),
    is_shared: str = Form(default=""),
    next_url: str = Form(default="/app"),
    ctx: OrgContext = Depends(require_permission("chatter", "read")),
) -> Response:
    if len(name.strip()) < 2:
        raise AppError(
            "validation.failed",
            status_code=422,
            params={"fields": [{"field": "name", "message": "يرجى إدخال اسم للمفضلة / Favorite name required."}]},
        )
    params = {k: v for k, v in (("q", q.strip()), ("stage", stage.strip()), ("group_by", group_by.strip()), ("mine", mine.strip())) if v}
    await request.app.state.saved_filter_service.create_filter(
        org_id=ctx.org_id,
        action_id=action_id,
        name=name,
        user_id=ctx.user_id,
        query_params=params,
        is_shared=is_shared.lower() in {"true", "1", "on"},
    )
    return _redirect_response(request, next_url)


@router.post("/app/saved-filters/{filter_id}/delete", include_in_schema=False)
async def delete_favorite_filter_web(
    filter_id: str,
    request: Request,
    next_url: str = Form(default="/app"),
    ctx: OrgContext = Depends(require_permission("chatter", "read")),
) -> Response:
    await request.app.state.saved_filter_service.delete_filter(
        org_id=ctx.org_id,
        filter_id=_parse_uuid(filter_id),
        user_id=ctx.user_id,
    )
    return _redirect_response(request, next_url)
