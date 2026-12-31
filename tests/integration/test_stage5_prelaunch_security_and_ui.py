"""Tests for Stage 5 Pre-Launch Security & UI Polish:
- Web UI RBAC enforcement on all mutating `ai_sales` POST routes (viewer -> 403)
- WhatsApp Webhook fail-closed when `whatsapp_app_secret` is unset
- Trusted-proxy-aware `resolve_client_ip` (resists X-Forwarded-For spoofing)
- Honest status badge rendering in Studio and Inbox templates
"""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from framework.runtime.config import Settings
from framework.security.rate_limit import parse_trusted_proxies, resolve_client_ip
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME


@pytest.mark.unit
def test_resolve_client_ip_respects_trusted_proxies_and_ignores_spoofing() -> None:
    trusted = parse_trusted_proxies("127.0.0.1, 10.0.0.1")

    # Direct connection from untrusted internet client: spoofed X-Forwarded-For MUST be ignored
    assert (
        resolve_client_ip(
            "198.51.100.77",
            forwarded_for="203.0.113.5",
            trusted_proxies=trusted,
        )
        == "198.51.100.77"
    )

    # Behind trusted reverse proxy (e.g. Cloud Run / Nginx at 10.0.0.1): picks rightmost untrusted hop
    assert (
        resolve_client_ip(
            "10.0.0.1",
            forwarded_for="198.51.100.9, 203.0.113.42, 127.0.0.1",
            trusted_proxies=trusted,
        )
        == "203.0.113.42"
    )

    # No X-Forwarded-For header falls back cleanly to direct peer
    assert resolve_client_ip("10.0.0.1", forwarded_for=None, trusted_proxies=trusted) == "10.0.0.1"


@pytest.mark.integration
async def test_stage5_web_rbac_whatsapp_fail_closed_and_honest_status_badges(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="stage5-prelaunch-security-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"elements": []})
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as admin_client:
        await admin_client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Stage5 Org",
                "org_slug": "stage5-org",
                "admin_email": "admin@stage5.eg",
                "admin_password": "Password#1234",
                "admin_name": "Stage5 Admin",
            },
        )
        admin_tok = (
            await admin_client.post(
                "/api/v1/auth/login",
                json={"email": "admin@stage5.eg", "password": "Password#1234", "org_slug": "stage5-org"},
            )
        ).json()["access_token"]
        admin_headers = {"Authorization": f"Bearer {admin_tok}"}

        # Create a read-only `viewer` user inside the same tenant
        created_viewer = await admin_client.post(
            "/api/v1/org/users",
            headers=admin_headers,
            json={
                "email": "viewer@stage5.eg",
                "full_name": "Read Only Viewer",
                "password": "Password#1234",
                "role": "viewer",
            },
        )
        assert created_viewer.status_code == 200

        # Create a hybrid campaign + lead + dry-run outreach so we can verify honest status badges in UI
        camp = (
            await admin_client.post(
                "/api/v1/ai-sales/studio/campaigns",
                headers=admin_headers,
                json={
                    "name": "حملة مراجعة الحالات",
                    "sector": "construction",
                    "country": "EG",
                    "cities": ["Cairo"],
                    "discovery_sources": ["osm_overpass"],
                    "autonomy_mode": "hybrid",
                },
            )
        ).json()
        await admin_client.post(
            f"/api/v1/ai-sales/studio/campaigns/{camp['id']}/run",
            headers=admin_headers,
        )
        leads = (await admin_client.get("/api/v1/ai-sales/leads", headers=admin_headers)).json()["leads"]
        lead_id = leads[0]["id"]
        await admin_client.post(
            f"/api/v1/ai-sales/leads/{lead_id}/outreach",
            headers=admin_headers,
            json={"channel": "email"},
        )

        # 1. WhatsApp Webhook MUST fail CLOSED (HTTP 403) when `whatsapp_app_secret` is not configured in Vault!
        wh_body = json.dumps(
            {"entry": [{"changes": [{"value": {"messages": [{"from": "201001112222", "text": {"body": "STOP"}}]}}]}]}
        ).encode("utf-8")
        wh_closed = await admin_client.post(
            "/api/v1/ai-sales/webhooks/whatsapp/stage5-org",
            content=wh_body,
            headers={"Content-Type": "application/json"},
        )
        assert wh_closed.status_code == 403
        assert wh_closed.json()["code"] == "ai_sales.whatsapp_secret_not_configured"

        # 2. Honest status badges render cleanly in Studio & Inbox HTML (translated via Babel, not raw keys)
        await admin_client.get("/auth/login")
        await admin_client.post(
            "/auth/login",
            data={"email": "admin@stage5.eg", "password": "Password#1234", "org_slug": "stage5-org"},
            follow_redirects=False,
        )
        studio_html = (await admin_client.get("/app/ai-sales-studio?tab=runs")).text
        assert "جزئي (بانتظار إكمال الربط)" in studio_html
        assert "غير مفعّل" in studio_html

        inbox_html = (await admin_client.get("/app/ai-sales-inbox")).text
        assert "محاكاة آمنة (Dry-Run)" in inbox_html

    # 3. Web UI RBAC: `viewer` role MUST get HTTP 403 on ALL mutating `ai_sales` Web POST routes!
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as viewer_client:
        await viewer_client.get("/auth/login")
        csrf_cookie = viewer_client.cookies.get(CSRF_COOKIE_NAME) or ""
        assert csrf_cookie
        login_res = await viewer_client.post(
            "/auth/login",
            data={"email": "viewer@stage5.eg", "password": "Password#1234", "org_slug": "stage5-org"},
            follow_redirects=False,
        )
        assert login_res.status_code == 303
        csrf_hdr = {CSRF_HEADER_NAME: csrf_cookie}

        forbidden_posts = [
            ("/app/ai-sales-settings/vault-key", {"secret_field": "brave_api_key", "secret_value": "hacked"}),
            ("/app/ai-sales-settings", {"daily_email_cap": "999"}),
            ("/app/ai-sales-studio/campaigns", {"name": "Viewer Forged Campaign"}),
            (f"/app/ai-sales-studio/campaigns/{camp['id']}/run", {}),
            (f"/app/ai-sales/{lead_id}/push-odoo", {}),
            (f"/app/ai-sales/{lead_id}/push-hubspot", {}),
            (f"/app/ai-sales/{lead_id}/handoff", {}),
            (f"/app/ai-sales-approvals/{lead_id}/decide", {"decision": "approved"}),
            ("/app/ai-sales-settings/docs", {"title": "Fake", "content": "Injected content"}),
            ("/app/ai-sales-settings/pdpl", {"contact_identifier": "a@b.eg", "status": "suppressed"}),
        ]
        for path, form_data in forbidden_posts:
            resp = await viewer_client.post(path, headers=csrf_hdr, data=form_data, follow_redirects=False)
            assert resp.status_code == 403, f"Viewer must be denied (403) on POST {path}, got {resp.status_code}"
