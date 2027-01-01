from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.manifest import ActionDefinition, ActionRegistry
from framework.kernel.menus import MenuItem, MenuRegistry
from framework.runtime.db import tenant_transaction
from framework.security.models import ApiKey
from framework.security.rate_limit import parse_trusted_proxies, resolve_client_ip
from framework.security.service import DEFAULT_UI_PREFS, AuthService
from framework.templates.engine import TemplateEngine
from framework.web.auth_deps import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME
from framework.web.middleware import LANG_COOKIE_NAME

router = APIRouter(include_in_schema=False)


@dataclass(slots=True)
class ViewRecord:
    id: str
    title: str
    subtitle: str
    meta: str


def sanitize_next_url(next_url: str | None, default: str = "/app") -> str:
    """Prevent open-redirect attacks: only allow single-slash relative internal paths."""
    if not next_url:
        return default
    candidate = next_url.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return default
    if candidate.startswith("/auth/logout"):
        return default
    return candidate


def register_core_actions(registry: ActionRegistry) -> None:
    """Register core platform actions with both declarative slugs and automatic action-<id> fallback."""
    core_actions = [
        ActionDefinition(
            id="core.users",
            module="core",
            path="users",
            model="security.user",
            title_key="nav.users",
            views=["list", "kanban", "form"],
            permission="users:read",
            icon="ti-users",
        ),
        ActionDefinition(
            id="core.audit_logs",
            module="core",
            path="audit-logs",
            model="security.audit_log",
            title_key="nav.audit_logs",
            views=["list", "form"],
            permission="audit:read",
            icon="ti-history",
        ),
        ActionDefinition(
            id="core.api_keys",
            module="core",
            path="api-keys",
            model="security.api_key",
            title_key="nav.api_keys",
            views=["list", "form"],
            permission="api_keys:read",
            icon="ti-key",
        ),
        ActionDefinition(
            id="core.approvals",
            module="core",
            path="approvals",
            model="ai.agent_run",
            title_key="nav.approvals",
            views=["list", "kanban", "form"],
            permission="hitl:approve",
            icon="ti-checkbox",
        ),
        ActionDefinition(
            id="core.automations",
            module="core",
            path="automations",
            model="core.automation_rule",
            title_key="nav.automations",
            views=["list"],
            permission="automations:read",
            icon="ti-bolt",
        ),
        ActionDefinition(
            id="core.jobs",
            module="core",
            path="jobs",
            model="core.scheduled_job",
            title_key="nav.jobs",
            views=["list"],
            permission="jobs:read",
            icon="ti-clock",
        ),
        ActionDefinition(
            id="core.system_info",
            module="core",
            path=None,  # Deliberately omits path -> automatic fallback /app/action-core-system-info
            model="core.system",
            title_key="nav.system_info",
            views=["list", "form"],
            permission=None,
            icon="ti-info-circle",
        ),
    ]
    for action in core_actions:
        if registry.resolve_path(action.resolved_path) is None:
            registry.register(action)


def register_core_menus(registry: MenuRegistry) -> None:
    """Register hierarchical sidebar MenuItems grouped cleanly by domain."""
    items = [
        MenuItem("dashboard", "لوحة التحكم", "Dashboard", icon="ti-home", url="/app", sequence=1),
        MenuItem("crm", "المبيعات والعملاء", "Sales & CRM", icon="ti-briefcase", sequence=10),
        MenuItem("ai_ops", "الذكاء والأتمتة", "AI & Automation", icon="ti-sparkles", sequence=20),
        MenuItem("ai_ops.approvals", "موافقات الوكلاء", "Approvals", icon="ti-checkbox", action_id="core.approvals", parent_id="ai_ops", sequence=1),
        MenuItem("ai_ops.automations", "قواعد الأتمتة", "Automation Rules", icon="ti-bolt", action_id="core.automations", parent_id="ai_ops", sequence=2),
        MenuItem("ai_ops.jobs", "المهام المجدولة", "Scheduled Jobs", icon="ti-clock", action_id="core.jobs", parent_id="ai_ops", sequence=3),
        MenuItem("admin_sec", "الإدارة والأمان", "Admin & Security", icon="ti-shield-lock", sequence=30),
        MenuItem("admin_sec.users", "المستخدمون", "Users", icon="ti-users", action_id="core.users", parent_id="admin_sec", sequence=1),
        MenuItem("admin_sec.audit", "سجل التدقيق", "Audit Logs", icon="ti-history", action_id="core.audit_logs", parent_id="admin_sec", sequence=2),
        MenuItem("admin_sec.api_keys", "مفاتيح API", "API Keys", icon="ti-key", action_id="core.api_keys", parent_id="admin_sec", sequence=3),
        MenuItem("admin_sec.apps", "التطبيقات والوحدات", "Apps & Modules", icon="ti-apps", url="/app/apps", parent_id="admin_sec", sequence=4),
        MenuItem("admin_sec.settings", "الإعدادات العامة", "General Settings", icon="ti-settings", url="/app/settings", parent_id="admin_sec", sequence=5),
        MenuItem("admin_sec.sysinfo", "معلومات النظام", "System Info", icon="ti-info-circle", action_id="core.system_info", parent_id="admin_sec", sequence=6),
    ]
    for item in items:
        registry.register(item)


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _full_path_with_query(request: Request) -> str:
    path = request.url.path
    return f"{path}?{request.url.query}" if request.url.query else path


async def _try_resolve_web_ctx(request: Request) -> OrgContext | None:
    auth_service: AuthService = request.app.state.auth_service
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.startswith("Bearer "):
        token = auth_header.removeprefix("Bearer ").strip()
        try:
            return await auth_service.resolve_bearer_context(token)
        except AppError:
            return None

    cookie_token = request.cookies.get(ACCESS_COOKIE_NAME, "").strip()
    if cookie_token:
        try:
            return await auth_service.resolve_bearer_context(cookie_token)
        except AppError:
            return None
    return None


def _redirect_to_login(request: Request) -> Response:
    next_target = quote(_full_path_with_query(request), safe="")
    login_url = f"/auth/login?next={next_target}"
    if _is_htmx(request):
        return Response(status_code=204, headers={"HX-Redirect": login_url})
    return RedirectResponse(url=login_url, status_code=302)


async def _render_dual_mode(
    request: Request,
    *,
    ctx: OrgContext,
    content_template: str,
    page_title: str,
    active_slug: str,
    breadcrumbs: list[dict[str, str]],
    extra_context: dict[str, Any] | None = None,
) -> HTMLResponse:
    templates: TemplateEngine = request.app.state.templates
    registry: ActionRegistry = request.app.state.action_registry
    menu_registry: MenuRegistry | None = getattr(request.app.state, "menu_registry", None)
    auth_service: AuthService = request.app.state.auth_service
    current_url = _full_path_with_query(request)
    user_orgs = await auth_service.list_user_organizations(ctx.user_id)
    menu_tree = menu_registry.build_tree(registry) if menu_registry is not None else []

    htmx_req = _is_htmx(request)
    theme_prefs = (
        dict(DEFAULT_UI_PREFS)
        if htmx_req
        else await auth_service.get_user_ui_preferences(ctx.user_id)
    )

    context: dict[str, Any] = {
        "locale": getattr(request.state, "locale", "ar"),
        "dir": getattr(request.state, "dir", "rtl"),
        "ctx": ctx,
        "user_orgs": user_orgs,
        "theme_prefs": theme_prefs,
        "page_title": page_title,
        "active_slug": active_slug,
        "nav_actions": registry.list_actions(),
        "menu_tree": menu_tree,
        "breadcrumbs": breadcrumbs,
        "content_template": content_template,
        "current_url": current_url,
        "oob": False,
    }
    if extra_context:
        context.update(extra_context)

    template_name = "partials/content_shell.html" if htmx_req else "base.html"
    html = templates.render_ui(template_name, context)
    headers = {"Vary": "HX-Request, Accept-Language"}
    if htmx_req:
        headers["HX-Push-Url"] = current_url
    return HTMLResponse(content=html, status_code=200, headers=headers)


async def _load_action_records(
    request: Request,
    ctx: OrgContext,
    action: ActionDefinition,
    search_query: str = "",
) -> tuple[list[str], list[ViewRecord]]:
    handlers: dict[str, Any] = getattr(request.app.state, "action_handlers", {})
    handler = handlers.get(action.id)
    if handler is not None and hasattr(handler, "load_records"):
        cols, recs = await handler.load_records(request, ctx, search_query=search_query)
        return list(cols), list(recs)

    auth_service: AuthService = request.app.state.auth_service
    q = search_query.strip().lower()
    records: list[ViewRecord] = []

    if action.id == "core.users":
        users = await auth_service.list_org_users(ctx.org_id)
        records = [
            ViewRecord(id=u["user_id"], title=u["full_name"], subtitle=u["email"], meta=u["role"])
            for u in users
        ]
        columns = ["Name", "Email", "Role"]
    elif action.id == "core.audit_logs":
        logs = await auth_service.list_audit_logs(ctx.org_id, limit=50)
        records = [
            ViewRecord(
                id=entry["id"],
                title=entry["action"],
                subtitle=f"{entry['resource']} ({entry['resource_id'] or '-'})",
                meta=entry["created_at"],
            )
            for entry in logs
        ]
        columns = ["Action", "Resource", "Timestamp"]
    elif action.id == "core.api_keys":
        async with tenant_transaction(ctx.org_id, request.app.state.session_factory) as session:
            rows = (await session.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))).scalars().all()
        records = [
            ViewRecord(
                id=str(k.id),
                title=k.name,
                subtitle=k.key_prefix,
                meta=", ".join(k.scopes_json or []),
            )
            for k in rows
        ]
        columns = ["Name", "Prefix", "Scopes"]
    elif action.id == "core.approvals":
        runs = await request.app.state.agent_runtime.list_runs(org_id=ctx.org_id, limit=50)
        records = [
            ViewRecord(
                id=r["thread_id"],
                title=f"{r['graph_name']} ({r['status']})",
                subtitle=r["thread_id"],
                meta=r["created_at"],
            )
            for r in runs
        ]
        columns = ["Run / Status", "Thread ID", "Created"]
    else:
        records = [
            ViewRecord(
                id="platform",
                title="AI-First Application Platform",
                subtitle=f"Action {action.id}",
                meta=f"Org {ctx.org_id}",
            )
        ]
        columns = ["Item", "Details", "Context"]

    if q:
        records = [
            r for r in records if q in r.title.lower() or q in r.subtitle.lower() or q in r.meta.lower()
        ]
    return columns, records


@router.get("/")
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/app", status_code=302)


@router.get("/set-lang/{lang}")
async def set_language(lang: str, request: Request, next: str | None = None) -> RedirectResponse:
    i18n: I18nService = request.app.state.i18n
    normalized = i18n.normalize_locale(lang) or i18n.default_locale
    target = sanitize_next_url(next, default="/app")
    response = RedirectResponse(url=target, status_code=303)
    response.set_cookie(
        key=LANG_COOKIE_NAME,
        value=normalized,
        httponly=False,
        samesite="lax",
        path="/",
        max_age=365 * 24 * 3600,
    )
    return response


@router.get("/auth/login")
async def login_page(request: Request, next: str | None = None) -> HTMLResponse:
    templates: TemplateEngine = request.app.state.templates
    safe_next = sanitize_next_url(next, default="/app")
    html = templates.render_ui(
        "auth/login.html",
        {
            "locale": getattr(request.state, "locale", "ar"),
            "dir": getattr(request.state, "dir", "rtl"),
            "next_url": safe_next,
            "login_return_url": _full_path_with_query(request),
            "error_message": None,
            "email_value": "",
            "active_db": request.app.state.settings.active_db_name,
            "db_manager_enabled": request.app.state.settings.is_db_manager_enabled,
        },
    )
    return HTMLResponse(content=html, status_code=200)


@router.post("/auth/login")
async def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    org_slug: str = Form(default=""),
    next: str = Form(default="/app"),
) -> Response:
    auth_service: AuthService = request.app.state.auth_service
    i18n: I18nService = request.app.state.i18n
    templates: TemplateEngine = request.app.state.templates
    safe_next = sanitize_next_url(next, default="/app")

    trusted = parse_trusted_proxies(request.app.state.settings.trusted_proxy_ips)
    client_ip = resolve_client_ip(
        request.client.host if request.client else None,
        forwarded_for=request.headers.get("X-Forwarded-For"),
        trusted_proxies=trusted,
    )
    try:
        tokens = await auth_service.login(
            email=email, password=password, org_slug=org_slug.strip() or None, client_ip=client_ip
        )
    except AppError as exc:
        locale = getattr(request.state, "locale", "ar")
        status_code = 429 if exc.status_code == 429 else 401
        err_key = "auth.rate_limited" if status_code == 429 else "auth.invalid_credentials"
        html = templates.render_ui(
            "auth/login.html",
            {
                "locale": locale,
                "dir": getattr(request.state, "dir", "rtl"),
                "next_url": safe_next,
                "login_return_url": f"/auth/login?next={quote(safe_next, safe='')}",
                "error_message": i18n.gettext(err_key, locale=locale),
                "email_value": email,
                "active_db": request.app.state.settings.active_db_name,
                "db_manager_enabled": request.app.state.settings.is_db_manager_enabled,
            },
        )
        headers = {"Retry-After": str(exc.params.get("retry_after", 300))} if status_code == 429 else None
        return HTMLResponse(content=html, status_code=status_code, headers=headers)

    is_secure = request.app.state.settings.is_strict_env
    response = RedirectResponse(url=safe_next, status_code=303)
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=tokens["access_token"],
        httponly=True,
        secure=is_secure,
        samesite="lax",
        path="/",
        max_age=30 * 60,
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=tokens["refresh_token"],
        httponly=True,
        secure=is_secure,
        samesite="lax",
        path="/api/v1/auth",
        max_age=14 * 24 * 3600,
    )
    return response


@router.post("/auth/logout")
async def logout_submit(request: Request) -> RedirectResponse:
    auth_service: AuthService = request.app.state.auth_service
    await auth_service.logout(request.cookies.get(REFRESH_COOKIE_NAME))
    response = RedirectResponse(url="/auth/login", status_code=303)
    response.delete_cookie(ACCESS_COOKIE_NAME, path="/")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/api/v1/auth")
    return response


@router.get("/app")
async def app_dashboard(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    title = i18n.gettext("nav.dashboard", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/dashboard.html",
        page_title=title,
        active_slug="",
        breadcrumbs=[{"label": title, "url": "/app"}],
    )


def _group_dict_records(
    records: list[dict[str, Any]],
    group_by: str,
    *,
    locale: str,
    empty_label: str,
    stage_labels: dict[str, str],
) -> list[tuple[str, list[dict[str, Any]]]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        raw = str(rec.get(group_by) or "").strip()
        label = stage_labels.get(raw, raw) if (group_by == "stage" and locale == "ar") else (raw or empty_label)
        if not label:
            label = empty_label
        buckets.setdefault(label, []).append(rec)
    return list(buckets.items())


async def _require_web_perm(request: Request, ctx: OrgContext, resource: str, action: str) -> None:
    if ctx.is_superadmin:
        return
    auth_service: AuthService = request.app.state.auth_service
    async with tenant_transaction(ctx.org_id, request.app.state.session_factory) as session:
        allowed = await auth_service.rbac.is_allowed(
            session,
            org_id=ctx.org_id,
            role=ctx.role,
            resource=resource,
            action=action,
            user_id=ctx.user_id,
            is_superadmin=ctx.is_superadmin,
        )
    if not allowed:
        raise AppError("auth.forbidden", status_code=403, params={"permission": f"{resource}:{action}"})


@router.get("/app/api-keys")
async def api_keys_web_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    auth_service: AuthService = request.app.state.auth_service
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    keys = await auth_service.list_api_keys(ctx.org_id)
    title = i18n.gettext("nav.api_keys", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/api_keys.html",
        page_title=title,
        active_slug="api-keys",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/api-keys"},
        ],
        extra_context={"api_keys": keys, "created_raw_key": ""},
    )


@router.post("/app/api-keys/new")
async def api_keys_web_create(
    request: Request,
    name: str = Form(...),
    scopes: str = Form(default="ai_sales:read"),
    expires_days: str = Form(default=""),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    auth_service: AuthService = request.app.state.auth_service
    await _require_web_perm(request, ctx, "api_keys", "write")
    parsed_scopes = [s.strip() for s in scopes.replace("،", ",").split(",") if s.strip()] or ["ai_sales:read"]
    exp_int = int(expires_days) if expires_days.strip().isdigit() else None
    created = await auth_service.create_api_key(actor=ctx, name=name, scopes=parsed_scopes, expires_days=exp_int)
    keys = await auth_service.list_api_keys(ctx.org_id)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    title = i18n.gettext("nav.api_keys", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/api_keys.html",
        page_title=title,
        active_slug="api-keys",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/api-keys"},
        ],
        extra_context={"api_keys": keys, "created_raw_key": created["api_key"]},
    )


@router.post("/app/api-keys/{key_id}/revoke")
async def api_keys_web_revoke(key_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    auth_service: AuthService = request.app.state.auth_service
    await _require_web_perm(request, ctx, "api_keys", "write")
    try:
        uid = UUID(key_id)
    except ValueError as exc:
        raise AppError("api_keys.invalid_id", status_code=400) from exc
    await auth_service.revoke_api_key(actor=ctx, key_id=uid)
    return RedirectResponse(url="/app/api-keys", status_code=303)


@router.get("/app/approvals")
async def approvals_web_page(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    runs = await request.app.state.agent_runtime.list_runs(org_id=ctx.org_id, limit=50)
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    title = i18n.gettext("nav.approvals", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/approvals.html",
        page_title=title,
        active_slug="approvals",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/approvals"},
        ],
        extra_context={"agent_runs": runs},
    )


@router.post("/app/approvals/{thread_id:path}/decide")
async def approvals_web_decide(
    thread_id: str,
    request: Request,
    approved: str = Form(default="1"),
    note: str = Form(default=""),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    await _require_web_perm(request, ctx, "hitl", "approve")
    is_approved = approved.strip() in {"1", "true", "yes"}
    await request.app.state.agent_runtime.resume_run(
        org_id=ctx.org_id,
        thread_id=thread_id,
        decision={"approved": is_approved, "note": note.strip(), "decided_by": str(ctx.user_id)},
    )
    return RedirectResponse(url="/app/approvals", status_code=303)


def _sort_dict_records(records: list[dict[str, Any]], sort_spec: str) -> tuple[list[dict[str, Any]], str, str]:
    raw = (sort_spec or "").strip()
    if not raw:
        return records, "", ""
    parts = raw.split(":", 1)
    field_name = parts[0].strip()
    direction = "desc" if len(parts) > 1 and parts[1].strip().lower() == "desc" else "asc"
    if not field_name:
        return records, "", ""

    def _sort_key(row: dict[str, Any]) -> tuple[int, Any]:
        val = row.get(field_name)
        if val is None or val == "":
            return (1, "")
        if isinstance(val, (int, float)):
            return (0, float(val))
        return (0, str(val).lower())

    ordered = sorted(records, key=_sort_key, reverse=(direction == "desc"))
    return ordered, field_name, direction


def _compute_column_totals(records: list[dict[str, Any]], columns: list[Any]) -> dict[str, str]:
    totals: dict[str, str] = {}
    for col in columns:
        if not getattr(col, "sum_footer", False):
            continue
        acc = 0.0
        has_num = False
        for row in records:
            val = row.get(col.name)
            if isinstance(val, (int, float)):
                acc += float(val)
                has_num = True
        if has_num:
            totals[col.name] = f"{acc:,.2f}".rstrip("0").rstrip(".")
    return totals


@router.get("/app/{slug}")
async def app_action_list(
    slug: str,
    request: Request,
    view: str | None = None,
    q: str = "",
    stage: str = "",
    group_by: str = "",
    mine: str = "",
    sort: str = "",
    page: int = 1,
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    registry: ActionRegistry = request.app.state.action_registry
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    action = registry.resolve_path(slug)
    if action is None:
        return await _render_spa_fallback(request, ctx=ctx, unmatched=f"/app/{slug}")

    view_mode = view if view in {"list", "kanban"} else action.default_view
    title = i18n.gettext(action.title_key, locale=locale)
    breadcrumbs = [
        {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
        {"label": title, "url": f"/app/{action.resolved_path}"},
    ]

    view_registry = getattr(request.app.state, "view_registry", None)
    handlers: dict[str, Any] = getattr(request.app.state, "action_handlers", {})
    handler = handlers.get(action.id)
    mine_only = mine.strip() in {"1", "true", "yes"}

    if view_registry is not None and handler is not None and hasattr(handler, "load_dict_records"):
        if view_mode == "kanban":
            kanban_view = view_registry.get_kanban_for_action(action.id)
            if kanban_view is not None:
                dict_records = await handler.load_dict_records(request, ctx, search_query=q, mine_only=mine_only)
                return await _render_dual_mode(
                    request,
                    ctx=ctx,
                    content_template="views/generic_kanban.html",
                    page_title=title,
                    active_slug=action.resolved_path,
                    breadcrumbs=breadcrumbs,
                    extra_context={
                        "action": action,
                        "kanban_view": kanban_view,
                        "dict_records": dict_records,
                        "search_query": q,
                    },
                )
        else:
            list_view = view_registry.get_list_for_action(action.id)
            if list_view is not None:
                dict_records = await handler.load_dict_records(request, ctx, search_query=q, mine_only=mine_only)
                active_filter = stage.strip()
                if active_filter and list_view.filter_field:
                    dict_records = [r for r in dict_records if r.get(list_view.filter_field) == active_filter]
                dict_records, sort_field, sort_dir = _sort_dict_records(dict_records, sort)
                column_totals = _compute_column_totals(dict_records, list_view.columns)
                active_group_by = group_by.strip()
                stage_map = {f.value: f.label for f in list_view.filters}
                grouped_records = (
                    _group_dict_records(
                        dict_records,
                        active_group_by,
                        locale=locale,
                        empty_label=i18n.gettext("ui.unassigned", locale=locale),
                        stage_labels=stage_map,
                    )
                    if active_group_by
                    else []
                )
                saved_filter_svc = getattr(request.app.state, "saved_filter_service", None)
                saved_filters = (
                    await saved_filter_svc.list_filters(org_id=ctx.org_id, action_id=action.id, user_id=ctx.user_id)
                    if saved_filter_svc is not None
                    else []
                )
                return await _render_dual_mode(
                    request,
                    ctx=ctx,
                    content_template="views/generic_list.html",
                    page_title=title,
                    active_slug=action.resolved_path,
                    breadcrumbs=breadcrumbs,
                    extra_context={
                        "action": action,
                        "list_view": list_view,
                        "dict_records": dict_records,
                        "grouped_records": grouped_records,
                        "saved_filters": saved_filters,
                        "active_filter": active_filter,
                        "active_group_by": active_group_by,
                        "mine_only": mine_only,
                        "search_query": q,
                        "sort_field": sort_field,
                        "sort_dir": sort_dir,
                        "column_totals": column_totals,
                    },
                )

    columns, records = await _load_action_records(request, ctx, action, search_query=q)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/action_list.html",
        page_title=title,
        active_slug=action.resolved_path,
        breadcrumbs=breadcrumbs,
        extra_context={
            "action": action,
            "view_mode": view_mode,
            "search_query": q,
            "page": max(1, page),
            "columns": columns,
            "records": records,
        },
    )


@router.get("/app/{slug}/new")
async def app_action_create(slug: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    registry: ActionRegistry = request.app.state.action_registry
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    action = registry.resolve_path(slug)
    if action is None:
        return await _render_spa_fallback(request, ctx=ctx, unmatched=f"/app/{slug}/new")

    action_title = i18n.gettext(action.title_key, locale=locale)
    new_label = i18n.gettext("ui.new_record", locale=locale)
    handlers: dict[str, Any] = getattr(request.app.state, "action_handlers", {})
    handler = handlers.get(action.id)
    create_tpl = getattr(handler, "create_template", None) or "views/action_form.html"
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template=create_tpl,
        page_title=f"{new_label} — {action_title}",
        active_slug=action.resolved_path,
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": action_title, "url": f"/app/{action.resolved_path}"},
            {"label": new_label, "url": f"/app/{action.resolved_path}/new"},
        ],
        extra_context={"action": action, "form_mode": "create", "record": None},
    )


@router.get("/app/{slug}/{record_id}")
async def app_action_detail(slug: str, record_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    registry: ActionRegistry = request.app.state.action_registry
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    action = registry.resolve_path(slug)
    if action is None:
        return await _render_spa_fallback(request, ctx=ctx, unmatched=f"/app/{slug}/{record_id}")

    _, records = await _load_action_records(request, ctx, action)
    match = next((r for r in records if r.id == record_id), None)
    record = match or ViewRecord(
        id=record_id,
        title=f"{action.model} #{record_id}",
        subtitle=f"Record {record_id}",
        meta=f"Org {ctx.org_id}",
    )
    action_title = i18n.gettext(action.title_key, locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/action_form.html",
        page_title=f"{record.title} — {action_title}",
        active_slug=action.resolved_path,
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": action_title, "url": f"/app/{action.resolved_path}"},
            {"label": record.title, "url": f"/app/{action.resolved_path}/{record_id}"},
        ],
        extra_context={"action": action, "form_mode": "detail", "record": record},
    )


@router.get("/app/{rest:path}")
async def app_spa_catchall_fallback(rest: str, request: Request) -> Response:
    """Server-Side Fallback (SPA Support): never return raw 404 under /app/*."""
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    return await _render_spa_fallback(request, ctx=ctx, unmatched=f"/app/{rest}")


async def _render_spa_fallback(request: Request, *, ctx: OrgContext, unmatched: str) -> HTMLResponse:
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    title = i18n.gettext("ui.page_not_found_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/not_found.html",
        page_title=title,
        active_slug="",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": unmatched},
        ],
        extra_context={"fallback_path": unmatched},
    )
