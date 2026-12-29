"""Tests for AI Sales Studio: Live Search Waterfall (OSM/Brave/Serper/RSS), Website ICP Import,
Domain Health, 8-Stage Workflow Runs, Lookalike, Sequences, Inbox & Direct Odoo 19 crm.lead Push.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from framework.kernel.context import OrgContext
from framework.runtime.config import Settings
from framework.runtime.db import tenant_transaction
from framework.web.app import create_app
from modules.ai_sales.providers import (
    BraveSearchProvider,
    MenaPortalsRssProvider,
    OpenStreetMapOverpassProvider,
    SerperSearchProvider,
    audit_domain_health,
    check_business_hours_window,
    detect_tech_from_html,
    import_icp_from_website,
)


@pytest.mark.asyncio
async def test_live_search_providers_website_import_and_domain_health() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "overpass" in url:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 101,
                            "tags": {
                                "name:ar": "شركة النيل للمقاولات الحديثة",
                                "office": "construction",
                                "website": "https://nile-modern.eg",
                                "addr:city": "Cairo",
                            },
                        },
                        {
                            "type": "node",
                            "id": 102,
                            "tags": {"name": "Aqarmap Directory", "website": "https://aqarmap.com.eg"},
                        },
                    ]
                },
            )
        if "api.search.brave.com" in url:
            return httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "المصرية للمقاولات | مستخلصات ومشاريع",
                                "url": "https://egyptian-build.eg",
                                "description": "مطلوب محاسب مقاولات وبرنامج ERP",
                            }
                        ]
                    }
                },
            )
        if "google.serper.dev" in url:
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "دار الإنشاءات السعودية",
                            "link": "https://dar-inshaat.sa/projects",
                            "snippet": "توسع ومشروع جديد بالرياض",
                        }
                    ]
                },
            )
        if "news.google.com/rss" in url:
            return httpx.Response(
                200,
                text="<rss><channel><item><title>ترسية مناقصة بنية تحتية لشركة الدلتا</title>"
                "<link>https://delta-infra.eg/news</link><description>مشروع جديد</description></item></channel></rss>",
            )
        if "microdatatc.com" in url:
            return httpx.Response(
                200,
                text="<html><head><title>MicroDataTC — Odoo ERP Construction</title>"
                "<meta name='description' content='حلول ERP للمقاولات والمستخلصات'></head>"
                "<body><script src='/web/assets_frontend/odoo.define'></script></body></html>",
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)

    osm_res = await OpenStreetMapOverpassProvider(transport=transport).search(sector="construction", country="EG", cities=["Cairo"])
    assert len(osm_res) == 1
    assert osm_res[0].domain == "nile-modern.eg"

    brave_res = await BraveSearchProvider(api_key="test-brave", transport=transport).search("محاسب مقاولات")
    assert len(brave_res) == 1
    assert brave_res[0].source_provider == "brave"

    serper_res = await SerperSearchProvider(api_key="test-serper", transport=transport).search("مقاولات الرياض", country="SA")
    assert len(serper_res) == 1
    assert serper_res[0].domain == "dar-inshaat.sa"

    rss_res = await MenaPortalsRssProvider(transport=transport).search("مناقصات مقاولات")
    assert len(rss_res) == 1
    assert rss_res[0].source_provider == "mena_portals"

    icp = await import_icp_from_website("https://microdatatc.com", transport=transport)
    assert icp["ok"] is True
    assert icp["sector"] == "construction"
    assert icp["detected_erp"] == "Odoo"

    tech = detect_tech_from_html("https://example.eg", "<html><body>wp-content /_next/static</body></html>")
    assert "WordPress" in tech.technologies
    assert "Next.js" in tech.technologies

    def _fake_dns(qname: str, rdtype: str) -> list[str]:
        if rdtype == "MX":
            return ["10 mail.microdatatc.com."]
        if qname == "microdatatc.com" and rdtype == "TXT":
            return ["v=spf1 include:_spf.google.com ~all"]
        if qname == "_dmarc.microdatatc.com":
            return ["v=DMARC1; p=quarantine"]
        if qname == "google._domainkey.microdatatc.com":
            return ["v=DKIM1; p=MIGfMA0GCSqGSIb3"]
        return []

    health = await audit_domain_health("sales@microdatatc.com", dns_lookup_fn=_fake_dns)
    assert health["score"] == 100
    assert health["status"] == "ready"
    assert health["dkim_selector"] == "google"

    ok_win, _ = check_business_hours_window(datetime(2026, 12, 28, 10, 0, tzinfo=UTC), tz_name="Africa/Cairo")
    assert ok_win is True
    fri_ok, _ = check_business_hours_window(datetime(2026, 12, 25, 10, 0, tzinfo=UTC), tz_name="Africa/Cairo")
    assert fri_ok is False


@pytest.mark.asyncio
async def test_ai_sales_studio_workflow_sequences_inbox_odoo_push_and_rls(migrated_test_db: str) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="ai-sales-studio-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    odoo_calls: list[dict[str, Any]] = []

    def _odoo_handler(request: httpx.Request) -> httpx.Response:
        odoo_calls.append({"url": str(request.url), "auth": request.headers.get("Authorization")})
        return httpx.Response(200, json=[19088])

    app.state.odoo_test_transport = httpx.MockTransport(_odoo_handler)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            boot_a = (
                await client.post(
                    "/api/v1/auth/bootstrap",
                    json={
                        "org_name": "Studio Alpha",
                        "org_slug": "studio-alpha",
                        "admin_email": "alpha@studio.eg",
                        "admin_password": "Password#1234",
                        "admin_name": "Studio Director",
                    },
                )
            ).json()
            org_a_id = UUID(boot_a["org_id"])
            token_a = (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "alpha@studio.eg", "password": "Password#1234", "org_slug": "studio-alpha"},
                )
            ).json()["access_token"]
            headers_a = {"Authorization": f"Bearer {token_a}"}

            await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Studio Beta",
                    "org_slug": "studio-beta",
                    "admin_email": "beta@studio.eg",
                    "admin_password": "Password#1234",
                    "admin_name": "Beta Director",
                },
            )
            token_b = (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "beta@studio.eg", "password": "Password#1234", "org_slug": "studio-beta"},
                )
            ).json()["access_token"]
            headers_b = {"Authorization": f"Bearer {token_b}"}

            # Store live Odoo 19 credentials in Tenant A's encrypted Vault
            await app.state.auth_service.put_secret(
                actor=OrgContext(org_id=org_a_id, user_id=UUID(boot_a["user_id"]), role="tenant_admin", is_superadmin=True),
                namespace="odoo",
                secret_key="connection",
                value={"base_url": "https://odoo19.test.local", "database": "prod_db", "api_key": "secret-key"},
            )
            # 1. Create 1-click vertical template campaign & run 8-stage workflow
            tpl_resp = await client.post("/api/v1/ai-sales/studio/templates/construction_eg_odoo", headers=headers_a)
            assert tpl_resp.status_code == 201
            camp_id = tpl_resp.json()["id"]

            run_resp = await client.post(f"/api/v1/ai-sales/studio/campaigns/{camp_id}/run", headers=headers_a)
            assert run_resp.status_code == 201
            run_data = run_resp.json()
            assert run_data["status"] == "waiting_human"
            assert run_data["discovered_count"] >= 1
            assert len(run_data["steps"]) == 8

            # 2. Generate Lookalike campaign from top-scored discovered leads
            look_resp = await client.post("/api/v1/ai-sales/studio/lookalike", headers=headers_a)
            assert look_resp.status_code == 201
            assert look_resp.json()["seed_count"] >= 1

            # 3. Create multi-step follow-up sequence & enroll qualified leads
            seq_resp = await client.post(
                "/api/v1/ai-sales/sequences",
                headers=headers_a,
                json={"name": "Construction 3-Touch", "channel": "email", "campaign_id": camp_id},
            )
            assert seq_resp.status_code == 201
            seq_id = seq_resp.json()["id"]

            enr_resp = await client.post(f"/api/v1/ai-sales/sequences/{seq_id}/enroll", headers=headers_a)
            assert enr_resp.status_code == 200
            assert enr_resp.json()["enrolled_count"] >= 1

            # 4. Push top lead directly to Odoo 19 crm.lead via Vault + /json/2
            leads = (await client.get("/api/v1/ai-sales/leads", headers=headers_a)).json()["leads"]
            assert len(leads) >= 1
            lead_id = leads[0]["id"]

            push_resp = await client.post(f"/api/v1/ai-sales/leads/{lead_id}/push-odoo", headers=headers_a)
            assert push_resp.status_code == 200
            push_data = push_resp.json()
            assert push_data["odoo_lead_id"] == "19088"
            assert push_data["mode"] == "live_json2"
            assert len(odoo_calls) == 1
            assert "/json/2/crm.lead/create" in odoo_calls[0]["url"]

            # 5. Rescore lead & verify Unified Inbox returns messages
            rescore_resp = await client.post(f"/api/v1/ai-sales/leads/{lead_id}/rescore", headers=headers_a)
            assert rescore_resp.status_code == 200

            await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/reply",
                headers=headers_a,
                json={"body": "مهتمين جداً نريد اجتماع تعريفي هذا الأسبوع", "channel": "email"},
            )
            inbox_resp = await client.get("/api/v1/ai-sales/inbox", headers=headers_a)
            assert inbox_resp.status_code == 200
            assert len(inbox_resp.json()["messages"]) >= 1

            # 6. Strict FORCE RLS isolation: Tenant B sees ZERO sequences, ZERO inbox messages, ZERO runs
            assert (await client.get("/api/v1/ai-sales/sequences", headers=headers_b)).json()["sequences"] == []
            assert (await client.get("/api/v1/ai-sales/inbox", headers=headers_b)).json()["messages"] == []
            summary_b = (await client.get("/api/v1/ai-sales/studio/summary", headers=headers_b)).json()
            assert summary_b["runs_count"] == 0
            assert summary_b["total_leads"] == 0
    finally:
        app.state.odoo_test_transport = None

    # Double-check PG catalog enforces FORCE RLS on both new Studio tables
    async with tenant_transaction(org_a_id, app.state.session_factory) as session:
        rows = (
            await session.execute(
                text(
                    "SELECT relname, relrowsecurity, relforcerowsecurity "
                    "FROM pg_class WHERE relname IN ('mod_ai_sales_workflow_runs', 'mod_ai_sales_sequences')"
                )
            )
        ).all()
        assert len(rows) == 2
        assert all(bool(r[1]) and bool(r[2]) for r in rows)
