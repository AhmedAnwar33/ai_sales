"""Comprehensive integration tests for ai_sales edge cases, Web CRUD, Odoo sync & guardrails."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.config import Settings
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME
from modules.ai_sales.campaign_execution import PostApprovalExecutor
from modules.ai_sales.service import AISalesService


class _FailingSMTP:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port

    def __enter__(self) -> _FailingSMTP:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def starttls(self) -> None:
        return None

    def login(self, _u: str, _p: str) -> None:
        return None

    def send_message(self, _msg: Any) -> None:
        raise RuntimeError("SMTP 554 relay rejected")


def _odoo_and_wa_transport(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "/json/2/crm.lead/create" in url:
        return httpx.Response(200, json=4401)
    if "/json/2/crm.lead/search_read" in url:
        return httpx.Response(
            200,
            json=[{"id": 4401, "name": "Synced", "stage_id": [4, "Won"], "probability": 100.0}],
        )
    if "api.hubapi.com" in url:
        return httpx.Response(201, json={"id": "HS-LIVE-777"})
    if "graph.facebook.com" in url:
        return httpx.Response(200, json={"messages": [{"id": "wamid.test.123"}]})
    return httpx.Response(200, json={"elements": []})


@pytest.mark.integration
async def test_ai_sales_web_crud_csv_guardrails_channels_and_odoo_sync(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="v2-coverage-edge-cases-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_transport = httpx.MockTransport(_odoo_and_wa_transport)
    app.state.odoo_test_transport = httpx.MockTransport(_odoo_and_wa_transport)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            slug = f"cov-{uuid4().hex[:8]}"
            boot = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Coverage Sales Org",
                    "org_slug": slug,
                    "admin_email": "admin@cov.eg",
                    "admin_password": "StrongPassword!123",
                    "admin_name": "Cov Admin",
                },
            )
            assert boot.status_code == 200
            org_id = UUID(boot.json()["org_id"])
            user_id = UUID(boot.json()["user_id"])
            tok = (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "admin@cov.eg", "password": "StrongPassword!123", "org_slug": slug},
                )
            ).json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            # 1. CSV import with valid, duplicate, and invalid rows + search filter
            csv_body = (
                "company_name,domain,sector,country,city,estimated_employees,branch_count,current_erp,signal_text\n"
                "المتحدة للمقاولات,united-build.eg,construction,EG,Cairo,120,3,Excel,نبحث عن ERP ومستخلصات\n"
                "المتحدة للمقاولات مكررة,united-build.eg,construction,EG,Cairo,120,3,Excel,duplicate\n"
                "X,bad.eg,construction,EG,Cairo,10,1,Excel,short name\n"
                "النخبة للإنشاءات,nokhba.sa,construction,SA,Riyadh,90,2,Manual,توسع مشروع جديد\n"
            )
            imp = await client.post("/api/v1/ai-sales/leads/import-csv", headers=hdr, json={"csv_text": csv_body})
            assert imp.status_code == 201
            assert imp.json()["imported_count"] == 2
            assert imp.json()["skipped_count"] == 2

            filtered = (await client.get("/api/v1/ai-sales/leads?q=united-build", headers=hdr)).json()["leads"]
            assert len(filtered) == 1
            lead_id = filtered[0]["id"]

            # 2. Channels: LinkedIn assisted + WhatsApp PDPL block -> Opt-In send + Copy linter block
            li_send = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/outreach",
                headers=hdr,
                json={"channel": "linkedin"},
            )
            assert li_send.status_code == 201
            assert li_send.json()["status"] == "queued_for_human_send"

            wa_blocked = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/outreach",
                headers=hdr,
                json={"channel": "whatsapp"},
            )
            assert wa_blocked.status_code == 422
            assert wa_blocked.json()["code"] == "ai_sales.pdpl_blocked"

            # Add opt-in decision maker + WhatsApp Cloud creds
            await client.put(
                "/api/v1/ai-sales/settings",
                headers=hdr,
                json={
                    "daily_email_cap": 1,
                    "email_dry_run": True,
                    "provider_keys": {
                        "whatsapp_token": "wa-live-tok",
                        "whatsapp_phone_number_id": "99887766",
                        "hubspot_access_token": "hs-live-tok",
                    },
                    "odoo": {
                        "base_url": "https://odoo19.example.com",
                        "database": "odoo19_prod",
                        "username": "admin@cov.eg",
                        "api_key": "odoo-api-key",
                    },
                },
            )
            dm = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/decision-makers",
                headers=hdr,
                json={
                    "full_name": "م. طارق منصور",
                    "job_title": "CFO",
                    "official_email": "tarek@united-build.eg",
                    "phone": "+201001234567",
                    "employer_domain": "united-build.eg",
                    "whatsapp_opt_in": True,
                },
            )
            assert dm.status_code == 201

            wa_ok = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/outreach",
                headers=hdr,
                json={"channel": "whatsapp"},
            )
            assert wa_ok.status_code == 201
            assert wa_ok.json()["status"] == "sent"
            assert wa_ok.json()["provider_message_id"] == "wamid.test.123"

            # Copy linter failure (first-touch URL link rejected)
            bad_copy = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/outreach",
                headers=hdr,
                json={
                    "channel": "email",
                    "subject": "عرض سريع",
                    "body": "مرحباً فريق المتحدة للمقاولات، تفضلوا بزيارة موقعنا https://spam.example.com لمراجعة تفاصيل الحلول المتكاملة للمقاولات.",
                },
            )
            assert bad_copy.status_code == 422
            assert bad_copy.json()["code"] == "ai_sales.copy_linter_failed"

            # Daily cap = 1: first email succeeds, second returns 429
            e1 = await client.post(f"/api/v1/ai-sales/leads/{lead_id}/outreach", headers=hdr, json={"channel": "email"})
            assert e1.status_code == 201
            e2 = await client.post(f"/api/v1/ai-sales/leads/{lead_id}/outreach", headers=hdr, json={"channel": "email"})
            assert e2.status_code == 429
            assert e2.json()["code"] == "ai_sales.daily_email_cap_reached"

            # Outside business hours (Friday) + SMTP failure (502)
            await client.put(
                "/api/v1/ai-sales/settings",
                headers=hdr,
                json={
                    "daily_email_cap": 20,
                    "email_dry_run": False,
                    "sending_start_hour": 9,
                    "sending_end_hour": 17,
                    "provider_keys": {
                        "smtp_host": "smtp.cov.eg",
                        "smtp_user": "sales@cov.eg",
                        "smtp_password": "secret",
                        "smtp_from_email": "sales@cov.eg",
                    },
                },
            )
            actor = OrgContext(org_id=org_id, user_id=user_id, role="tenant_admin", is_superadmin=False)
            svc_fail = AISalesService(
                app.state.session_factory,
                auth_service=app.state.auth_service,
                smtp_factory=_FailingSMTP,
            )
            with pytest.raises(AppError) as oob_exc:
                await svc_fail.send_outreach(
                    actor=actor,
                    lead_id=UUID(lead_id),
                    channel="email",
                    now_utc=datetime(2027, 1, 8, 10, 0, tzinfo=UTC),  # Friday in Cairo
                )
            assert oob_exc.value.code == "ai_sales.outside_business_hours"

            with pytest.raises(AppError) as smtp_exc:
                await svc_fail.send_outreach(
                    actor=actor,
                    lead_id=UUID(lead_id),
                    channel="email",
                    now_utc=datetime(2027, 1, 5, 10, 0, tzinfo=UTC),  # Tuesday 12:00 Cairo
                )
            assert smtp_exc.value.code == "ai_sales.smtp_send_failed"

            # PostApprovalExecutor blocked Stage 7 returns structured blocked dict (never crashes)
            executor = PostApprovalExecutor(app.state.session_factory, sales_service=svc_fail)
            blocked_res = await executor.execute_approved_lead(
                actor=actor,
                lead_id=UUID(lead_id),
                execute_stage7=True,
                now_utc=datetime(2027, 1, 8, 10, 0, tzinfo=UTC),
            )
            assert blocked_res["executed"] is False
            assert blocked_res["status"] == "blocked"
            assert blocked_res["error_code"] == "ai_sales.outside_business_hours"

            # 3. Odoo 19 push + sync-back + live HubSpot push
            odoo_push = await client.post(f"/api/v1/ai-sales/leads/{lead_id}/push-odoo", headers=hdr)
            assert odoo_push.status_code == 200
            assert odoo_push.json()["odoo_lead_id"] == "4401"

            odoo_sync = await client.post("/api/v1/ai-sales/odoo/sync-back", headers=hdr)
            assert odoo_sync.status_code == 200

            hs_live = await client.post(f"/api/v1/ai-sales/leads/{lead_id}/push-hubspot", headers=hdr)
            assert hs_live.status_code == 200
            assert "HS-LIVE-777" in str(hs_live.json())

            # 4. Brain dashboard, connectivity, RAG test, usage summary, campaigns API
            await client.post(
                "/api/v1/ai-sales/knowledge",
                headers=hdr,
                json={"title": "تسعير سري", "content": "قائمة أسعار داخلية للإدارة فقط.", "visibility": "admin_only"},
            )
            rag_member = (
                await client.post("/api/v1/ai-sales/knowledge/test", headers=hdr, json={"query": "تسعير", "test_role": "member"})
            ).json()
            assert rag_member["hits"] == []
            rag_admin = (
                await client.post("/api/v1/ai-sales/knowledge/test", headers=hdr, json={"query": "تسعير", "test_role": "admin"})
            ).json()
            assert len(rag_admin["hits"]) >= 1

            assert (await client.get("/api/v1/ai-sales/dashboard", headers=hdr)).status_code == 200
            assert (await client.get("/api/v1/ai-sales/connectivity", headers=hdr)).status_code == 200
            assert (await client.get("/api/v1/ai-sales/usage", headers=hdr)).status_code == 200

            c_api = await client.post("/api/v1/ai-sales/campaigns", headers=hdr, json={"name": "حملة CRUD"})
            assert c_api.status_code == 201
            assert len((await client.get("/api/v1/ai-sales/campaigns", headers=hdr)).json()["campaigns"]) >= 1

            # 5. Web UI routes in routes.py (/app/ai-sales/new, detail, update, stage, campaigns)
            await client.get("/auth/login")
            csrf = client.cookies.get(CSRF_COOKIE_NAME, "")
            wlog = await client.post(
                "/auth/login",
                data={"org_slug": slug, "email": "admin@cov.eg", "password": "StrongPassword!123", "csrf_token": csrf},
                follow_redirects=False,
            )
            assert wlog.status_code == 303
            wh = {"X-CSRF-Token": client.cookies.get(CSRF_COOKIE_NAME, csrf)}

            assert (await client.get("/app/ai-sales/new")).status_code == 200
            new_post = await client.post(
                "/app/ai-sales/new",
                headers=wh,
                data={"company_name": "شركة البنيان الحديثة", "domain": "bonyan.eg", "sector": "construction", "country": "EG"},
                follow_redirects=False,
            )
            assert new_post.status_code == 303
            new_lead_url = new_post.headers["location"]
            assert (await client.get(new_lead_url)).status_code == 200

            upd_post = await client.post(
                new_lead_url,
                headers=wh,
                data={
                    "company_name": "شركة البنيان المحدّثة",
                    "domain": "bonyan.eg",
                    "sector": "construction",
                    "country": "EG",
                    "city": "New Cairo",
                    "estimated_employees": "150",
                    "branch_count": "2",
                    "current_erp": "Excel",
                    "stage": "scored",
                },
                follow_redirects=False,
            )
            assert upd_post.status_code == 303

            assert (await client.get("/app/ai-sales-campaigns/new")).status_code == 200
            camp_web = await client.post(
                "/app/ai-sales-campaigns/new",
                headers=wh,
                data={"name": "حملة الويب", "sector": "construction", "country": "EG", "city": "Cairo"},
                follow_redirects=False,
            )
            assert camp_web.status_code == 303
            assert (await client.get("/app/ai-sales-dashboard")).status_code == 200
