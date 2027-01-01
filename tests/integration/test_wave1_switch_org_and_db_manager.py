from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from framework.runtime.config import get_settings
from framework.runtime.db_manager import (
    create_platform_database,
    drop_platform_database,
    list_platform_databases,
)
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME


@pytest.mark.integration
async def test_health_exposes_active_database_name(migrated_test_db: str) -> None:
    assert migrated_test_db
    cfg = get_settings().model_copy(update={"admin_passwd": "MasterTest#2027"})
    app = create_app(cfg)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.json()["database"] == cfg.active_db_name
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_db_manager_page_loads_and_rejects_wrong_master_password(migrated_test_db: str) -> None:
    assert migrated_test_db
    cfg = get_settings().model_copy(update={"admin_passwd": "MasterTest#2027"})
    app = create_app(cfg)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            mgr = await client.get("/web/database/manager")
            assert mgr.status_code == 200
            assert cfg.active_db_name in mgr.text

            bad = await client.post(
                "/web/database/drop",
                data={"master_password": "wrong", "db_name": "nonexistent_db"},
            )
            assert bad.status_code == 403
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_switch_org_enforces_csrf_token(migrated_test_db: str) -> None:
    assert migrated_test_db
    cfg = get_settings().model_copy(update={"admin_passwd": "MasterTest#2027"})
    app = create_app(cfg)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            slug_a = f"sw-a-{uuid4().hex[:6]}"
            email = f"switcher-{uuid4().hex[:6]}@demo.local"
            boot_a = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_slug": slug_a,
                    "org_name": "Switch Corp A",
                    "admin_email": email,
                    "admin_name": "Switcher",
                    "admin_password": "Password#2027",
                    "default_locale": "ar",
                },
            )
            assert boot_a.status_code in (200, 201)

            login_page = await client.get("/auth/login")
            assert login_page.status_code == 200
            assert "/web/database/manager" in login_page.text
            csrf_tok = client.cookies.get(CSRF_COOKIE_NAME, "")
            assert csrf_tok

            login_res = await client.post(
                "/auth/login",
                data={"email": email, "password": "Password#2027", "org_slug": slug_a, "csrf_token": csrf_tok},
                follow_redirects=False,
            )
            assert login_res.status_code == 303

            forged = await client.post(
                "/switch-org",
                data={"org_id": boot_a.json()["org_id"], "next": "/app"},
                follow_redirects=False,
            )
            assert forged.status_code == 403

            valid = await client.post(
                "/switch-org",
                data={"org_id": boot_a.json()["org_id"], "next": "/app", "csrf_token": csrf_tok},
                follow_redirects=False,
            )
            assert valid.status_code == 303
            assert valid.headers["location"] == "/app"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_postgres_create_list_and_drop_database_lifecycle(migrated_test_db: str) -> None:
    assert migrated_test_db
    cfg = get_settings().model_copy(update={"admin_passwd": "MasterTest#2027"})
    temp_db = f"aifw_tmp_{uuid4().hex[:8]}"
    repo_root = Path(__file__).resolve().parents[2]
    try:
        new_cfg = create_platform_database(cfg, db_name=temp_db, root_dir=repo_root)
        assert new_cfg.active_db_name == temp_db
        dbs = list_platform_databases(cfg)
        assert temp_db in [d["name"] for d in dbs]
    finally:
        drop_platform_database(cfg, db_name=temp_db)
