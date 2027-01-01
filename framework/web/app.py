from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from framework.ai.automation import AutomationEngine, SchedulerService
from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.mcp_server import PlatformMCPServer
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.i18n.catalogs import I18nService
from framework.kernel import PLATFORM_VERSION
from framework.kernel.errors import AppError
from framework.kernel.events import EventBus
from framework.kernel.loader import ModuleLoader
from framework.kernel.manifest import ActionRegistry
from framework.kernel.menus import MenuRegistry
from framework.kernel.registry import ProviderRegistry
from framework.kernel.views import ViewRegistry, WidgetRegistry
from framework.runtime.chatter import ChatterService
from framework.runtime.config import Settings, get_settings, validate_runtime_security
from framework.runtime.crud import ModelRegistry
from framework.runtime.db import make_async_engine, make_session_factory, unscoped_transaction
from framework.runtime.extensions import ModelExtensionRegistry
from framework.runtime.module_data import ExternalDataService
from framework.runtime.module_lifecycle import ModuleLifecycleService
from framework.runtime.notifications import NotificationService
from framework.runtime.saved_filters import SavedFilterService
from framework.runtime.sequences import SequenceService
from framework.security.service import AuthService
from framework.templates.documents import DocumentService
from framework.templates.engine import TemplateEngine
from framework.web.admin import mount_admin
from framework.web.csrf import CSRFMiddleware
from framework.web.error_wizard import (
    make_app_error_response,
    make_unhandled_error_response,
    make_validation_error_response,
)
from framework.web.middleware import LocaleMiddleware
from framework.web.routes_ai import router as ai_router
from framework.web.routes_auth import router as auth_router
from framework.web.routes_auto_crud import router as auto_crud_router
from framework.web.routes_automation import router as automation_router
from framework.web.routes_db_manager import router as db_manager_router
from framework.web.routes_notifications import router as notifications_router
from framework.web.routes_users_web import router as users_web_router
from framework.web.routes_web import register_core_actions, register_core_menus
from framework.web.routes_web import router as web_router
from framework.web.routes_workspace import router as workspace_router

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _resolve_addons_paths(cfg: Settings) -> list[Path]:
    return cfg.resolve_addons_paths(_REPO_ROOT)


def _parse_disabled_modules(cfg: Settings) -> set[str]:
    return {m.strip().lower() for m in cfg.disabled_modules.split(",") if m.strip()}


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    validate_runtime_security(cfg)

    engine = make_async_engine(cfg=cfg)
    session_factory = make_session_factory(engine)
    event_bus = EventBus()
    action_registry = ActionRegistry(prefix="/app")
    register_core_actions(action_registry)
    menu_registry = MenuRegistry()
    register_core_menus(menu_registry)
    provider_registry = ProviderRegistry()
    widget_registry = WidgetRegistry()
    view_registry = ViewRegistry()
    auth_service = AuthService(session_factory, cfg=cfg)
    i18n_service = I18nService(default_locale=cfg.default_locale)
    templates = TemplateEngine(
        i18n=i18n_service,
        action_registry=action_registry,
        widget_registry=widget_registry,
        theme_name="tabler_rtl",
    )
    document_service = DocumentService(templates)
    sequence_service = SequenceService(session_factory)
    saved_filter_service = SavedFilterService(session_factory)

    # Phase 4: AI Engineering Engine services
    llm_gateway = LiteLLMGateway(cfg=cfg)
    rag_service = HybridRAGService(session_factory, cfg=cfg)
    agent_runtime = DurableAgentRuntime(session_factory, cfg=cfg)
    mcp_server = PlatformMCPServer(rag_service=rag_service, agent_runtime=agent_runtime)

    # P1 Execution Engine: Unified Chatter, Notifications, Event Automation Rules, and Async Scheduler
    chatter_service = ChatterService(session_factory)
    notification_service = NotificationService(session_factory)
    notification_service.register_on_bus(event_bus)
    automation_engine = AutomationEngine(
        session_factory,
        chatter=chatter_service,
        agent_runtime=agent_runtime,
        event_bus=event_bus,
    )
    automation_engine.register_on_bus()
    scheduler_service = SchedulerService(
        session_factory,
        automation_engine=automation_engine,
        poll_seconds=cfg.scheduler_poll_seconds,
    )

    module_loader = ModuleLoader()
    loaded_modules = module_loader.load_all(
        _resolve_addons_paths(cfg),
        disabled_modules=_parse_disabled_modules(cfg),
    )
    for mod in loaded_modules:
        if mod.locales_dir:
            i18n_service.register_catalog_dir(mod.locales_dir)
        if mod.templates_dir:
            templates.add_ui_search_path(mod.templates_dir)
        if mod.prompts_dir:
            templates.add_prompt_search_path(mod.prompts_dir)

    module_loader.register_actions(action_registry)
    module_loader.register_menus(menu_registry)
    module_loader.register_providers(provider_registry)
    module_loader.register_widgets(widget_registry)
    module_loader.register_views(view_registry)
    module_loader.extend_views(view_registry)
    action_handlers: dict[str, Any] = {}
    module_loader.register_action_handlers(action_handlers)

    admin_engine: AsyncEngine | None = None

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if cfg.enable_scheduler and cfg.app_env.strip().lower() != "test":
            scheduler_service.start_background_loop()
        try:
            yield
        finally:
            await scheduler_service.stop_background_loop()
            await engine.dispose()
            if admin_engine is not None:
                await admin_engine.dispose()

    app = FastAPI(
        title="AI-First Application Platform",
        version=PLATFORM_VERSION,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.event_bus = event_bus
    app.state.action_registry = action_registry
    app.state.menu_registry = menu_registry
    app.state.action_handlers = action_handlers
    app.state.provider_registry = provider_registry
    app.state.widget_registry = widget_registry
    app.state.view_registry = view_registry
    app.state.model_extension_registry = ModelExtensionRegistry()
    app.state.model_registry = ModelRegistry(extension_registry=app.state.model_extension_registry)
    app.state.external_data_service = ExternalDataService(session_factory)
    app.state.module_lifecycle = ModuleLifecycleService(session_factory)
    app.state.module_loader = module_loader
    app.state.auth_service = auth_service
    app.state.i18n = i18n_service
    app.state.templates = templates
    app.state.document_service = document_service
    app.state.sequence_service = sequence_service
    app.state.saved_filter_service = saved_filter_service
    app.state.llm_gateway = llm_gateway
    app.state.rag_service = rag_service
    app.state.agent_runtime = agent_runtime
    app.state.mcp_server = mcp_server
    app.state.chatter_service = chatter_service
    app.state.notification_service = notification_service
    app.state.automation_engine = automation_engine
    app.state.scheduler_service = scheduler_service

    app.add_middleware(CSRFMiddleware)
    app.add_middleware(LocaleMiddleware, i18n=i18n_service)

    static_dir = _REPO_ROOT / "themes" / "tabler_rtl" / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> Response:
        return make_app_error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> Response:
        return make_validation_error_response(request, exc)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> Response:
        return make_unhandled_error_response(request, exc)

    app.include_router(auth_router)
    app.include_router(db_manager_router)
    app.include_router(ai_router)
    app.include_router(auto_crud_router)
    app.include_router(automation_router)
    app.include_router(notifications_router)
    app.include_router(users_web_router)
    app.include_router(workspace_router)
    module_loader.register_routes(app)
    module_loader.extend_models(app.state.model_extension_registry)
    app.state.model_registry.attach_extension_registry(app.state.model_extension_registry)
    for spec in app.state.model_registry.list_specs():
        if spec.expose_mcp:
            mcp_server.register_crud_model(spec)
    app.include_router(web_router)

    admin_engine = mount_admin(app, cfg)
    app.state.admin_engine = admin_engine

    @app.get("/health")
    async def health() -> dict[str, Any]:
        db_ok = False
        vector_ok = False
        async with unscoped_transaction(session_factory) as session:
            db_ok = (await session.execute(text("SELECT 1"))).scalar_one() == 1
            vector_ok = (
                await session.execute(text("SELECT extname FROM pg_extension WHERE extname = 'vector'"))
            ).scalar_one_or_none() == "vector"
        return {
            "status": "ok" if (db_ok and vector_ok) else "degraded",
            "database": cfg.active_db_name,
            "postgres": db_ok,
            "pgvector": vector_ok,
            "modules": [m.name for m in module_loader.loaded_modules()],
            "actions_count": len(action_registry.list_actions()),
            "views_count": len(view_registry.list_views()),
            "widgets_count": len(widget_registry.list_widgets()),
            "mcp_tools": [t["name"] for t in mcp_server.list_tools_metadata()],
            "providers": provider_registry.list_providers(),
        }

    return app
