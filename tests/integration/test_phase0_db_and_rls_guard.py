from __future__ import annotations

import httpx
import pytest
from sqlalchemy import text

from framework.runtime.config import Settings
from framework.runtime.db import GLOBAL_TABLES, make_async_engine
from framework.web.app import create_app


@pytest.mark.integration
async def test_phase0_health_endpoint_and_pgvector(migrated_test_db: str) -> None:
    app = create_app(Settings(app_env="test", database_url=migrated_test_db, _env_file=None))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/health")
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["status"] == "ok"
        assert data["postgres"] is True
        assert data["pgvector"] is True


@pytest.mark.integration
async def test_ci_rls_coverage_guard_enforces_force_rls_on_all_tenant_tables(migrated_test_db: str) -> None:
    """
    Permanent CI RLS Guard (Trap #1):
    Fails immediately if ANY table in public schema outside GLOBAL_TABLES lacks ENABLE + FORCE ROW LEVEL SECURITY.
    """
    engine = make_async_engine(migrated_test_db)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        """
                        SELECT c.relname AS table_name,
                               c.relrowsecurity AS rls_enabled,
                               c.relforcerowsecurity AS rls_forced
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind = 'r'
                        ORDER BY c.relname
                        """
                    )
                )
            ).mappings().all()
    finally:
        await engine.dispose()

    missing_rls = [
        r["table_name"]
        for r in rows
        if r["table_name"] not in GLOBAL_TABLES and not (r["rls_enabled"] and r["rls_forced"])
    ]
    assert not missing_rls, f"Tables missing ENABLE+FORCE RLS: {missing_rls}"
