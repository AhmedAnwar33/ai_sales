from __future__ import annotations

from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text

from framework.runtime.config import Settings
from framework.runtime.db import (
    make_async_engine,
    make_session_factory,
    tenant_transaction,
    unscoped_transaction,
)
from framework.security.models import ApiKey, AuditLog, RolePermission, TenantSecret
from framework.web.app import create_app


def _make_cfg(migrated_test_db: str) -> Settings:
    return Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="integration-test-jwt-secret-0123456789",
        _env_file=None,  # type: ignore[call-arg]
    )


async def _bootstrap_and_login(
    client: httpx.AsyncClient,
    *,
    prefix: str,
    password: str = "Password#1234",
) -> tuple[UUID, dict[str, str], dict[str, str]]:
    tag = uuid4().hex[:6]
    slug = f"{prefix}-{tag}"
    email = f"admin-{tag}@{prefix}.local"
    res = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"Org {slug}",
            "admin_email": email,
            "admin_name": f"Admin {tag}",
            "admin_password": password,
        },
    )
    assert res.status_code == 200, res.text
    org_id = UUID(res.json()["org_id"])

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password, "org_slug": slug},
    )
    assert login.status_code == 200, login.text
    tokens = login.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    return org_id, tokens, headers


@pytest.mark.integration
async def test_runtime_role_is_nosuperuser_nobypassrls(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    engine = make_async_engine(migrated_test_db, cfg=cfg)
    sf = make_session_factory(engine)
    try:
        async with unscoped_transaction(sf) as session:
            role_row = (
                await session.execute(
                    text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                )
            ).mappings().one()
            assert role_row["rolsuper"] is False
            assert role_row["rolbypassrls"] is False
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_rotating_refresh_token_and_replay_family_revocation(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            tag = uuid4().hex[:6]
            slug = f"rft-{tag}"
            email = f"rft-{tag}@acme.eg"
            boot = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_slug": slug,
                    "org_name": "Refresh Co",
                    "admin_email": email,
                    "admin_name": "Refresh Admin",
                    "admin_password": "Password#1234",
                },
            )
            assert boot.status_code == 200
            org_id = boot.json()["org_id"]

            login = await client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": "Password#1234", "org_slug": slug},
            )
            assert login.status_code == 200
            assert "aifw_refresh_token" in login.headers.get("set-cookie", "")
            tokens = login.json()

            me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
            assert me.status_code == 200
            assert me.json()["org_id"] == org_id
            assert me.json()["role"] == "tenant_admin"

            old_refresh = tokens["refresh_token"]
            refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
            assert refreshed.status_code == 200, refreshed.text
            new_refresh = refreshed.json()["refresh_token"]
            assert new_refresh != old_refresh

            replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
            assert replay.status_code == 401
            assert replay.json()["code"] == "auth.refresh_token_reused"

            after_compromise = await client.post("/api/v1/auth/refresh", json={"refresh_token": new_refresh})
            assert after_compromise.status_code == 401
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_tenant_secrets_and_force_rls_cross_tenant_isolation(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    app = create_app(cfg)
    engine = make_async_engine(migrated_test_db, cfg=cfg)
    sf = make_session_factory(engine)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            _org_a_id, _tok_a, headers_a = await _bootstrap_and_login(client, prefix="rls-a")
            org_b_id, _tok_b, headers_b = await _bootstrap_and_login(client, prefix="rls-b")

            put_sec = await client.put(
                "/api/v1/org/secrets/llm/gemini",
                headers=headers_a,
                json={"value": {"api_key": "secret-acme-key"}},
            )
            assert put_sec.status_code == 200

            get_sec_a = await client.get("/api/v1/org/secrets/llm/gemini", headers=headers_a)
            assert get_sec_a.status_code == 200
            assert get_sec_a.json()["value"] == {"api_key": "secret-acme-key"}

            get_sec_b = await client.get("/api/v1/org/secrets/llm/gemini", headers=headers_b)
            assert get_sec_b.status_code == 404

            async with unscoped_transaction(sf) as session:
                assert (await session.execute(select(TenantSecret))).scalars().all() == []
                assert (await session.execute(select(RolePermission))).scalars().all() == []
                assert (await session.execute(select(AuditLog))).scalars().all() == []
                assert (await session.execute(select(ApiKey))).scalars().all() == []

            async with tenant_transaction(org_b_id, sf) as session:
                assert (await session.execute(select(TenantSecret))).scalars().all() == []
                perms_b = (await session.execute(select(RolePermission))).scalars().all()
                assert len(perms_b) > 0
                assert all(p.org_id == org_b_id for p in perms_b)
    finally:
        await engine.dispose()
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_pycasbin_viewer_role_blocked_from_secrets_and_users(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            tag = uuid4().hex[:6]
            slug = f"rbac-{tag}"
            admin_email = f"admin-{tag}@rbac.local"
            viewer_email = f"viewer-{tag}@rbac.local"
            await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_slug": slug,
                    "org_name": "RBAC Co",
                    "admin_email": admin_email,
                    "admin_name": "Admin",
                    "admin_password": "Password#1234",
                },
            )
            login_a = await client.post(
                "/api/v1/auth/login",
                json={"email": admin_email, "password": "Password#1234", "org_slug": slug},
            )
            headers_a = {"Authorization": f"Bearer {login_a.json()['access_token']}"}

            create_viewer = await client.post(
                "/api/v1/org/users",
                headers=headers_a,
                json={
                    "email": viewer_email,
                    "full_name": "Viewer User",
                    "password": "ViewerPass#123",
                    "role": "viewer",
                },
            )
            assert create_viewer.status_code == 200

            login_v = await client.post(
                "/api/v1/auth/login",
                json={"email": viewer_email, "password": "ViewerPass#123", "org_slug": slug},
            )
            headers_v = {"Authorization": f"Bearer {login_v.json()['access_token']}"}

            assert (await client.get("/api/v1/org/secrets/llm/gemini", headers=headers_v)).status_code == 403
            assert (await client.get("/api/v1/org/users", headers=headers_v)).status_code == 403
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_scoped_api_key_rls_enforcement_and_tampered_prefix_rejection(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            org_a_id, _tok_a, headers_a = await _bootstrap_and_login(client, prefix="key-a")
            org_b_id, _tok_b, _headers_b = await _bootstrap_and_login(client, prefix="key-b")

            key_res = await client.post(
                "/api/v1/org/api-keys",
                headers=headers_a,
                json={"name": "Audit Reader Bot", "scopes": ["audit:read"], "expires_days": 30},
            )
            assert key_res.status_code == 200
            raw_api_key = key_res.json()["api_key"]
            assert raw_api_key.startswith(f"sk_live_{org_a_id.hex}_")

            audit_res = await client.get("/api/v1/org/audit-logs", headers={"X-API-Key": raw_api_key})
            assert audit_res.status_code == 200
            assert len(audit_res.json()["logs"]) >= 2

            denied_res = await client.get("/api/v1/org/secrets/llm/gemini", headers={"X-API-Key": raw_api_key})
            assert denied_res.status_code == 403
            assert denied_res.json()["code"] == "auth.forbidden_scope"

            tampered_key = raw_api_key.replace(org_a_id.hex, org_b_id.hex)
            tampered_res = await client.get("/api/v1/org/audit-logs", headers={"X-API-Key": tampered_key})
            assert tampered_res.status_code == 401
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
