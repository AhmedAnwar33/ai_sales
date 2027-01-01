"""Wave 3 Workspace Routes: `/app/profile`, `/app/apps`, `/app/settings`, `Ctrl+K` Commands & Record-Aware AI Copilot."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.mcp_server import PlatformMCPServer
from framework.ai.rag import HybridRAGService
from framework.i18n.catalogs import I18nService
from framework.kernel import PLATFORM_VERSION
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.crud import ModelRegistry
from framework.runtime.db import unscoped_transaction
from framework.runtime.module_lifecycle import ModuleLifecycleService
from framework.security.models import User
from framework.web.auth_deps import get_current_org_context
from framework.web.routes_web import _redirect_to_login, _render_dual_mode, _try_resolve_web_ctx

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["workspace-ux"])


class CopilotAskPayload(BaseModel):
    question: str = Field(..., min_length=1, max_length=1500)
    model_name: str = Field(default="", max_length=120)
    record_id: str = Field(default="", max_length=64)


class _CopilotReplySchema(BaseModel):
    answer: str
    suggested_actions: list[str] = Field(default_factory=list)


class ThemePrefsPayload(BaseModel):
    colorMode: Literal["light", "dark", "auto"] = "auto"
    primaryColor: Literal["blue", "odoo", "emerald", "indigo", "teal", "orange", "rose"] = "blue"
    themeBase: Literal["slate", "gray", "zinc", "neutral", "stone"] = "slate"
    radiusMode: Literal["sharp", "default", "soft"] = "default"
    fontFamily: Literal["cairo", "system", "mono"] = "cairo"
    fontSize: Literal["small", "medium", "large"] = "medium"
    sidebarMode: Literal["light", "dark"] = "light"
    navLayout: Literal["navbar", "sidebar"] = "navbar"
    containerWidth: Literal["default", "fluid", "boxed"] = "default"
    navbarBehavior: Literal["default", "sticky"] = "sticky"
    navStyle: Literal["attached", "floating"] = "attached"
    offcanvasStyle: Literal["attached", "floating"] = "attached"


@router.get("/app/profile")
async def profile_page(request: Request, saved: str = "") -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    async with unscoped_transaction(request.app.state.session_factory) as session:
        user = (await session.execute(select(User).where(User.id == ctx.user_id))).scalar_one_or_none()
        if user is None:
            raise AppError("users.not_found", status_code=404)
        profile = {
            "email": user.email,
            "full_name": user.full_name,
            "phone": user.phone or "",
            "locale": user.locale or "ar",
            "timezone": user.timezone or "Africa/Cairo",
        }

    title = i18n.gettext("workspace.profile_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/profile.html",
        page_title=title,
        active_slug="profile",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/profile"},
        ],
        extra_context={"profile": profile, "saved": saved == "1"},
    )


@router.post("/app/profile")
async def profile_save(
    request: Request,
    full_name: str = Form(default=""),
    phone: str = Form(default=""),
    locale: str = Form(default="ar"),
    timezone: str = Form(default="Africa/Cairo"),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    clean_name = full_name.strip()
    if len(clean_name) < 2:
        raise AppError("users.invalid_name", status_code=422)
    safe_locale = "en" if locale.strip().lower() == "en" else "ar"
    safe_tz = (timezone.strip() or "Africa/Cairo")[:64]

    async with unscoped_transaction(request.app.state.session_factory) as session:
        user = (await session.execute(select(User).where(User.id == ctx.user_id))).scalar_one_or_none()
        if user is None:
            raise AppError("users.not_found", status_code=404)
        user.full_name = clean_name[:160]
        user.phone = phone.strip()[:64]
        user.locale = safe_locale
        user.timezone = safe_tz

    resp = RedirectResponse(url="/app/profile?saved=1", status_code=303)
    resp.set_cookie("aifw_lang", safe_locale, httponly=False, samesite="lax", path="/", max_age=365 * 24 * 3600)
    return resp


@router.get("/app/apps")
async def apps_catalog_page(request: Request, msg: str = "") -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    loader = request.app.state.module_loader
    cfg = request.app.state.settings
    repo_root = Path(__file__).resolve().parents[2]
    addons_paths = cfg.resolve_addons_paths(repo_root)
    lifecycle: ModuleLifecycleService = request.app.state.module_lifecycle
    loaded_map = {m.name: m for m in loader.loaded_modules()}
    await lifecycle.sync_loaded_modules(loader.loaded_modules())
    db_modules = await lifecycle.list_modules(addons_paths, loaded_names=set(loaded_map.keys()))

    disabled_set = {m.strip().lower() for m in (cfg.disabled_modules or "").split(",") if m.strip()}
    apps_list: list[dict[str, Any]] = []
    for item in db_modules:
        mod = loaded_map.get(item["name"])
        first_url = (
            f"/app/{mod.manifest.actions[0].resolved_path}"
            if (mod and mod.manifest.actions and item["state"] == "installed")
            else ""
        )
        apps_list.append(
            {
                **item,
                "status": "disabled" if item["name"] in disabled_set else item["state"],
                "open_url": first_url,
            }
        )

    title = i18n.gettext("workspace.apps_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/apps.html",
        page_title=title,
        active_slug="apps",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/apps"},
        ],
        extra_context={
            "apps": apps_list,
            "can_manage_apps": ctx.role == "tenant_admin" or ctx.is_superadmin,
            "status_msg": msg,
            "addons_paths": [str(p) for p in addons_paths],
        },
    )


@router.post("/app/apps/{module_name}/{action}")
async def apps_lifecycle_web_action(
    module_name: str,
    action: str,
    request: Request,
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    if ctx.role != "tenant_admin" and not ctx.is_superadmin:
        raise AppError("auth.forbidden", status_code=403)

    cfg = request.app.state.settings
    repo_root = Path(__file__).resolve().parents[2]
    addons_paths = cfg.resolve_addons_paths(repo_root)
    lifecycle: ModuleLifecycleService = request.app.state.module_lifecycle
    loaded_map = {m.name: m for m in request.app.state.module_loader.loaded_modules()}
    plugin = loaded_map[module_name].plugin if module_name in loaded_map else None

    clean_action = action.strip().lower()
    if clean_action == "install":
        await lifecycle.install_module(
            module_name,
            root_dir=repo_root,
            addons_paths=addons_paths,
            cfg=cfg,
            model_registry=request.app.state.model_registry,
            ctx=ctx,
            run_migrations=False,
            plugin=plugin,
        )
    elif clean_action == "upgrade":
        await lifecycle.upgrade_module(
            module_name,
            root_dir=repo_root,
            addons_paths=addons_paths,
            cfg=cfg,
            model_registry=request.app.state.model_registry,
            ctx=ctx,
            run_migrations=False,
            plugin=plugin,
        )
    elif clean_action == "uninstall":
        await lifecycle.uninstall_module(
            module_name,
            root_dir=repo_root,
            addons_paths=addons_paths,
            cfg=cfg,
            model_registry=request.app.state.model_registry,
            extension_registry=request.app.state.model_extension_registry,
            ctx=ctx,
            purge_data=True,
            downgrade_schema=False,
            plugin=plugin,
        )
    else:
        raise AppError("module.invalid_action", status_code=422, params={"action": action})
    return RedirectResponse(url=f"/app/apps?msg={module_name}:{clean_action}", status_code=303)


@router.get("/api/v1/modules")
async def list_modules_api(
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    _ = ctx
    cfg = request.app.state.settings
    repo_root = Path(__file__).resolve().parents[2]
    addons_paths = cfg.resolve_addons_paths(repo_root)
    lifecycle: ModuleLifecycleService = request.app.state.module_lifecycle
    loaded = request.app.state.module_loader.loaded_modules()
    await lifecycle.sync_loaded_modules(loaded)
    modules = await lifecycle.list_modules(addons_paths, loaded_names={m.name for m in loaded})
    return {"modules": modules, "count": len(modules)}


@router.post("/api/v1/modules/{module_name}/{action}")
async def module_lifecycle_api(
    module_name: str,
    action: str,
    request: Request,
    with_demo: bool = False,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    if ctx.role != "tenant_admin" and not ctx.is_superadmin:
        raise AppError("auth.forbidden", status_code=403)
    cfg = request.app.state.settings
    repo_root = Path(__file__).resolve().parents[2]
    addons_paths = cfg.resolve_addons_paths(repo_root)
    lifecycle: ModuleLifecycleService = request.app.state.module_lifecycle
    loaded = request.app.state.module_loader.loaded_modules()
    await lifecycle.sync_loaded_modules(loaded)
    loaded_map = {m.name: m for m in loaded}
    plugin = loaded_map[module_name].plugin if module_name in loaded_map else None

    clean_action = action.strip().lower()
    if clean_action == "install":
        return await lifecycle.install_module(
            module_name,
            root_dir=repo_root,
            addons_paths=addons_paths,
            cfg=cfg,
            model_registry=request.app.state.model_registry,
            ctx=ctx,
            with_demo=with_demo,
            run_migrations=False,
            plugin=plugin,
        )
    if clean_action == "upgrade":
        return await lifecycle.upgrade_module(
            module_name,
            root_dir=repo_root,
            addons_paths=addons_paths,
            cfg=cfg,
            model_registry=request.app.state.model_registry,
            ctx=ctx,
            with_demo=with_demo,
            run_migrations=False,
            plugin=plugin,
        )
    if clean_action == "uninstall":
        return await lifecycle.uninstall_module(
            module_name,
            root_dir=repo_root,
            addons_paths=addons_paths,
            cfg=cfg,
            model_registry=request.app.state.model_registry,
            extension_registry=request.app.state.model_extension_registry,
            ctx=ctx,
            purge_data=True,
            downgrade_schema=False,
            plugin=plugin,
        )
    raise AppError("module.invalid_action", status_code=422, params={"action": action})


@router.get("/app/settings")
async def general_settings_hub(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)

    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    cfg = request.app.state.settings
    llm: LiteLLMGateway = request.app.state.llm_gateway
    mcp: PlatformMCPServer = request.app.state.mcp_server
    model_registry: ModelRegistry = request.app.state.model_registry
    loaded_names = [m.name for m in request.app.state.module_loader.loaded_modules()]

    title = i18n.gettext("workspace.settings_title", locale=locale)
    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/settings_hub.html",
        page_title=title,
        active_slug="settings",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": title, "url": "/app/settings"},
        ],
        extra_context={
            "platform_version": PLATFORM_VERSION,
            "active_db": cfg.active_db_name,
            "config_file": cfg.config_file or "(env)",
            "app_env": cfg.app_env,
            "llm_model": cfg.litellm_default_model,
            "llm_configured": llm.has_api_key("fast"),
            "langfuse_enabled": llm.is_langfuse_enabled,
            "mcp_tools_count": len(mcp.list_tools_metadata()),
            "registered_models": [s.model_name for s in model_registry.list_specs()],
            "loaded_modules": loaded_names,
        },
    )


@router.get("/api/v1/workspace/commands")
async def workspace_command_palette_items(
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    """Return user-scoped quick navigation commands for the Ctrl+K Command Palette."""
    i18n: I18nService = request.app.state.i18n
    locale = getattr(request.state, "locale", "ar")
    items: list[dict[str, str]] = [
        {"title": i18n.gettext("nav.dashboard", locale=locale), "url": "/app", "icon": "ti-home", "group": "Core"},
        {"title": i18n.gettext("workspace.profile_title", locale=locale), "url": "/app/profile", "icon": "ti-user-circle", "group": "Core"},
        {"title": i18n.gettext("workspace.apps_title", locale=locale), "url": "/app/apps", "icon": "ti-apps", "group": "Core"},
        {"title": i18n.gettext("workspace.settings_title", locale=locale), "url": "/app/settings", "icon": "ti-settings", "group": "Core"},
    ]
    if request.app.state.settings.is_db_manager_enabled:
        items.append(
            {"title": i18n.gettext("db_mgr.title", locale=locale), "url": "/web/database/manager", "icon": "ti-database", "group": "Admin"}
        )
    seen = {item["url"] for item in items}

    menu_registry = getattr(request.app.state, "menu_registry", None)
    action_registry = request.app.state.action_registry
    if menu_registry is not None:
        for grp in menu_registry.build_tree(action_registry):
            raw_grp = str(grp.get("label_en") if (locale == "en" and grp.get("label_en")) else grp.get("label") or "Apps")
            grp_label = i18n.gettext(raw_grp, locale=locale)
            for child in grp.get("children", []):
                url = str(child.get("url") or "")
                if url and url not in seen:
                    seen.add(url)
                    raw_child = str(
                        child.get("label_en") if (locale == "en" and child.get("label_en")) else child.get("label") or url
                    )
                    child_label = i18n.gettext(raw_child, locale=locale)
                    items.append(
                        {
                            "title": child_label,
                            "url": url,
                            "icon": str(child.get("icon") or "ti-arrow-right"),
                            "group": grp_label,
                        }
                    )

    for action in action_registry.list_actions():
        url = f"/app/{action.resolved_path}"
        if url not in seen:
            seen.add(url)
            items.append(
                {
                    "title": i18n.gettext(action.title_key, locale=locale),
                    "url": url,
                    "icon": action.icon or "ti-bolt",
                    "group": action.module,
                }
            )

    model_registry: ModelRegistry = request.app.state.model_registry
    searchable_models = [
        s.model_name
        for s in model_registry.list_specs()
        if s.expose_api and ctx.has_permission(s.permission_resource, "read")
    ]
    return {"commands": items, "searchable_models": searchable_models}


async def _load_open_record_for_copilot(
    request: Request,
    ctx: OrgContext,
    model_name: str,
    record_id: str,
) -> dict[str, Any] | None:
    clean_model = model_name.strip().lower()
    clean_id = record_id.strip()
    if not clean_model or not clean_id:
        return None
    registry: ModelRegistry = request.app.state.model_registry
    spec = registry.get(clean_model)
    if spec is None or not ctx.has_permission(spec.permission_resource, "read"):
        return None
    try:
        uid = UUID(clean_id)
    except ValueError:
        return None
    try:
        return await spec.service.read(ctx, uid)
    except AppError:
        return None


@router.post("/api/v1/ai/copilot/ask")
async def record_aware_ai_copilot(
    payload: CopilotAskPayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    """Record-Aware In-Screen AI Assistant enforcing FORCE RLS, RecordScopePolicy, and RAG Pre-Retrieval ACL."""
    record_ctx = await _load_open_record_for_copilot(request, ctx, payload.model_name, payload.record_id)
    rag: HybridRAGService = request.app.state.rag_service
    mcp: PlatformMCPServer = request.app.state.mcp_server
    llm: LiteLLMGateway = request.app.state.llm_gateway
    locale = getattr(request.state, "locale", "ar")

    search_terms = payload.question
    if record_ctx:
        search_terms = f"{payload.question} {record_ctx.get('display_name', '')} {record_ctx.get('sector', '')} {record_ctx.get('company', '')}"

    rag_hits = await rag.hybrid_search(
        org_id=ctx.org_id,
        role=ctx.role,
        query=search_terms,
        limit=3,
        is_superadmin=ctx.is_superadmin,
    )
    allowed_tools = [
        t["name"]
        for t in mcp.list_tools_metadata()
        if not t.get("permission")
        or (":" in t["permission"] and ctx.has_permission(*t["permission"].split(":", 1)))
    ]

    mode = "local_grounded"
    suggested_actions: list[str] = []
    answer = ""

    if llm.has_api_key("fast"):
        try:
            prompt = (
                f"أجب بلغة المستخدم ({locale}) باختصار عملي اعتماداً فقط على السجل المفتوح ومقتطفات RAG:\n"
                f"السؤال: {payload.question}\n"
                f"السجل المفتوح ({payload.model_name}): {record_ctx or 'لا يوجد سجل محدد'}\n"
                f"مقتطفات المعرفة المعتمدة (RAG): {[h.get('content', '')[:220] for h in rag_hits]}\n"
                f"الأدوات المتاحة لدور المستخدم ({ctx.role}): {allowed_tools}"
            )
            structured, _ = await llm.complete_structured(
                [{"role": "user", "content": prompt}],
                _CopilotReplySchema,
                org_id=ctx.org_id,
                model_alias="fast",
                max_retries=1,
            )
            answer = structured.answer.strip()
            suggested_actions = list(structured.suggested_actions)[:4]
            mode = "litellm_rag"
        except Exception as exc:  # noqa: BLE001
            logger.debug("copilot_llm_fallback", error=str(exc))

    if not answer:
        parts: list[str] = []
        if record_ctx:
            rec_title = str(record_ctx.get("display_name") or record_ctx.get("id"))
            stage_val = record_ctx.get("stage") or "—"
            if locale == "en":
                parts.append(f"Open record: {rec_title} ({payload.model_name}, stage={stage_val}).")
            else:
                parts.append(f"السجل المفتوح حالياً: {rec_title} (المرحلة: {stage_val}).")
            suggested_actions.append(
                f"Review Chatter & stage transitions for {rec_title}"
                if locale == "en"
                else f"مراجعة سجل المحادثات (Chatter) وتحديث المرحلة لـ {rec_title}"
            )
        if rag_hits:
            snippet = str(rag_hits[0].get("content") or "")[:220].strip()
            parts.append(
                f"Top RAG knowledge match ({rag_hits[0].get('title', 'Doc')}): {snippet}"
                if locale == "en"
                else f"أقرب مستند معرفي معتمد لصلاحيتك ({rag_hits[0].get('title', 'مستند')}): {snippet}"
            )
        else:
            parts.append(
                "No matching company knowledge documents were found for your role."
                if locale == "en"
                else "لم يتم العثور على مستندات معرفة مطابقة لدورك الحالي — يمكنك إضافتها من مكتبة المعرفة RAG."
            )
        answer = "\n".join(parts)

    return {
        "mode": mode,
        "actor_role": ctx.role,
        "record_detected": bool(record_ctx),
        "record_summary": (
            {"model": payload.model_name, "id": record_ctx["id"], "display_name": record_ctx.get("display_name", "")}
            if record_ctx
            else None
        ),
        "rag_hits_count": len(rag_hits),
        "allowed_mcp_tools": allowed_tools,
        "answer": answer,
        "suggested_actions": suggested_actions,
    }


@router.get("/api/v1/workspace/theme-prefs")
async def get_workspace_theme_prefs(
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    """Return the signed-in user's server-saved UI/Theme preferences."""
    prefs = await request.app.state.auth_service.get_user_ui_preferences(ctx.user_id)
    return {"preferences": prefs}


@router.put("/api/v1/workspace/theme-prefs")
async def update_workspace_theme_prefs(
    payload: ThemePrefsPayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    """Persist the signed-in user's Tabler UI/Theme preferences in PostgreSQL (`users.ui_preferences_json`)."""
    saved = await request.app.state.auth_service.update_user_ui_preferences(
        ctx.user_id, payload.model_dump()
    )
    return {"status": "saved", "preferences": saved}
