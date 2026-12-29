from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from sqlalchemy import text

from framework.kernel.manifest import ActionRegistry
from framework.kernel.registry import ProviderRegistry
from framework.runtime.config import Settings, get_settings, validate_runtime_security
from framework.runtime.db import make_async_engine, make_session_factory, unscoped_transaction


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    validate_runtime_security(cfg)

    engine = make_async_engine(cfg=cfg)
    session_factory = make_session_factory(engine)
    action_registry = ActionRegistry(prefix="/app")
    provider_registry = ProviderRegistry()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="AI-First Application Platform",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.action_registry = action_registry
    app.state.provider_registry = provider_registry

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
            "postgres": db_ok,
            "pgvector": vector_ok,
            "actions_count": len(action_registry.list_actions()),
            "providers": provider_registry.list_providers(),
        }

    return app
