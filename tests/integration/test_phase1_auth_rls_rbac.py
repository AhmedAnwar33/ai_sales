from __future__ import annotations

from uuid import UUID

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


@pytest.mark.integration
async def test_phase1_auth_rotating_refresh_reuse_detection_rls_rbac_and_api_keys(migrated_test_db: str) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="integration-test-jwt-secret-0123456789",
        _env_file=None,
    )
    app = create_app(cfg)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Verify runtime PostgreSQL role is genuinely NOSUPERUSER + NOBYPASSRLS
        engine = make_async_engine(migrated_test_db, cfg=cfg)
        session_factory = make_session_factory(engine)
        try:
            async with unscoped_transaction(session_factory) as session:
                role_row = (
                    await session.execute(
                        text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                    )
                ).mappings().one()
                assert role_row["rolsuper"] is False
                assert role_row["rolbypassrls"] is False

            # 2. Bootstrap Org A and Org B
            res_a = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_slug": "acme-eg",
                    "org_name": "Acme Egypt",
                    "admin_email": "admin@acme.eg",
                    "admin_name": "Acme Admin",
                    "admin_password": "Password#1234",
                },
            )
            assert res_a.status_code == 200, res_a.text
            org_a_id = UUID(res_a.json()["org_id"])

            res_b = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_slug": "delta-sa",
                    "org_name": "Delta KSA",
                    "admin_email": "admin@delta.sa",
                    "admin_name": "Delta Admin",
                    "admin_password": "Password#5678",
                },
            )
            assert res_b.status_code == 200, res_b.text
            org_b_id = UUID(res_b.json()["org_id"])

            # 3. Login Org A admin -> check HttpOnly refresh cookie + /auth/me
            login_a = await client.post(
                "/api/v1/auth/login",
                json={"email": "admin@acme.eg", "password": "Password#1234", "org_slug": "acme-eg"},
            )
            assert login_a.status_code == 200, login_a.text
            tokens_a = login_a.json()
            assert "aifw_refresh_token" in login_a.headers.get("set-cookie", "")
            headers_a = {"Authorization": f"Bearer {tokens_a['access_token']}"}

            me_a = await client.get("/api/v1/auth/me", headers=headers_a)
            assert me_a.status_code == 200, me_a.text
            assert me_a.json()["org_id"] == str(org_a_id)
            assert me_a.json()["role"] == "tenant_admin"

            # 4. Rotating Refresh Token + Reuse Detection (revokes entire token family!)
            old_refresh = tokens_a["refresh_token"]
            refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
            assert refreshed.status_code == 200, refreshed.text
            new_refresh = refreshed.json()["refresh_token"]
            assert new_refresh != old_refresh

            # Replaying old_refresh MUST fail with 401 AND revoke the newly issued token too
            replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
            assert replay.status_code == 401
            assert replay.json()["code"] == "auth.refresh_token_reused"

            after_compromise = await client.post("/api/v1/auth/refresh", json={"refresh_token": new_refresh})
            assert after_compromise.status_code == 401

            # 5. Store encrypted secret & audit logs inside Org A
            put_sec = await client.put(
                "/api/v1/org/secrets/llm/gemini",
                headers=headers_a,
                json={"value": {"api_key": "secret-acme-key"}},
            )
            assert put_sec.status_code == 200, put_sec.text

            get_sec_a = await client.get("/api/v1/org/secrets/llm/gemini", headers=headers_a)
            assert get_sec_a.status_code == 200
            assert get_sec_a.json()["value"] == {"api_key": "secret-acme-key"}

            # 6. Login Org B admin -> HTTP & Database FORCE RLS Isolation Proof
            login_b = await client.post(
                "/api/v1/auth/login",
                json={"email": "admin@delta.sa", "password": "Password#5678", "org_slug": "delta-sa"},
            )
            assert login_b.status_code == 200, login_b.text
            headers_b = {"Authorization": f"Bearer {login_b.json()['access_token']}"}

            # Org B cannot read Org A's secret via HTTP
            get_sec_b = await client.get("/api/v1/org/secrets/llm/gemini", headers=headers_b)
            assert get_sec_b.status_code == 404

            # Direct DB check: unscoped transaction (no app.org_id) sees ZERO rows in all 4 RLS tables!
            async with unscoped_transaction(session_factory) as session:
                assert (await session.execute(select(TenantSecret))).scalars().all() == []
                assert (await session.execute(select(RolePermission))).scalars().all() == []
                assert (await session.execute(select(AuditLog))).scalars().all() == []
                assert (await session.execute(select(ApiKey))).scalars().all() == []

            # Direct DB check: Org B transaction sees ZERO of Org A's secrets or audit logs!
            async with tenant_transaction(org_b_id, session_factory) as session:
                secrets_b = (await session.execute(select(TenantSecret))).scalars().all()
                assert secrets_b == []
                perms_b = (await session.execute(select(RolePermission))).scalars().all()
                assert len(perms_b) > 0
                assert all(p.org_id == org_b_id for p in perms_b)

            # 7. Granular PyCasbin RBAC: create viewer user in Org A and verify 403 on write/secrets
            create_viewer = await client.post(
                "/api/v1/org/users",
                headers=headers_a,
                json={
                    "email": "viewer@acme.eg",
                    "full_name": "Acme Viewer",
                    "password": "ViewerPass#123",
                    "role": "viewer",
                },
            )
            assert create_viewer.status_code == 200, create_viewer.text

            login_viewer = await client.post(
                "/api/v1/auth/login",
                json={"email": "viewer@acme.eg", "password": "ViewerPass#123", "org_slug": "acme-eg"},
            )
            assert login_viewer.status_code == 200, login_viewer.text
            headers_viewer = {"Authorization": f"Bearer {login_viewer.json()['access_token']}"}

            # Viewer cannot read secrets or create users
            assert (await client.get("/api/v1/org/secrets/llm/gemini", headers=headers_viewer)).status_code == 403
            assert (await client.get("/api/v1/org/users", headers=headers_viewer)).status_code == 403

            # 8. Scoped API Keys (X-API-Key) operating strictly inside FORCE RLS
            key_res = await client.post(
                "/api/v1/org/api-keys",
                headers=headers_a,
                json={"name": "Audit Reader Bot", "scopes": ["audit:read"], "expires_days": 30},
            )
            assert key_res.status_code == 200, key_res.text
            raw_api_key = key_res.json()["api_key"]
            assert raw_api_key.startswith(f"sk_live_{org_a_id.hex}_")

            # Allowed scope succeeds
            audit_res = await client.get("/api/v1/org/audit-logs", headers={"X-API-Key": raw_api_key})
            assert audit_res.status_code == 200, audit_res.text
            assert len(audit_res.json()["logs"]) >= 2

            # Out-of-scope endpoint is rejected with 403
            denied_res = await client.get("/api/v1/org/secrets/llm/gemini", headers={"X-API-Key": raw_api_key})
            assert denied_res.status_code == 403
            assert denied_res.json()["code"] == "auth.forbidden_scope"

            # Tampered org prefix in API key is rejected by FORCE RLS with 401
            tampered_key = raw_api_key.replace(org_a_id.hex, org_b_id.hex)
            tampered_res = await client.get("/api/v1/org/audit-logs", headers={"X-API-Key": tampered_key})
            assert tampered_res.status_code == 401
        finally:
            await engine.dispose()
