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
    app.state.ai_sales_test_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "elements": [
                    {
                        "type": "node",
                        "id": 501,
                        "tags": {
                            "name:ar": "شركة المستقبل للمقاولات",
                            "office": "construction",
                            "website": "https://future-build.eg",
                            "addr:city": "Cairo",
                        },
                    }
                ]
            },
        )
        if "overpass" in str(req.url)
        else httpx.Response(
            200,
            text="<rss><channel><item><title>مناقصة مقاولات جديدة لشركة الوادي</title>"
            "<link>https://wadi-contracting.eg/tender</link><description>مشروع توسع</description></item></channel></rss>",
        )
    )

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

            # 2. Enrich top discovered lead with anchored CFO so it qualifies as a high-score Lookalike seed
            leads_discovered = (await client.get("/api/v1/ai-sales/leads", headers=headers_a)).json()["leads"]
            assert len(leads_discovered) >= 1
            seed_lead = leads_discovered[0]
            dm_resp = await client.post(
                f"/api/v1/ai-sales/leads/{seed_lead['id']}/decision-makers",
                headers=headers_a,
                json={
                    "full_name": "م. خالد منصور",
                    "job_title": "CFO",
                    "official_email": f"cfo@{seed_lead['domain']}",
                    "employer_domain": seed_lead["domain"],
                },
            )
            assert dm_resp.status_code == 201

            # Generate Lookalike campaign from top-scored discovered leads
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
        app.state.ai_sales_test_transport = None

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


@pytest.mark.asyncio
async def test_pluggable_adapters_and_tenant_settings_switchboard_rls(migrated_test_db: str) -> None:
    from modules.ai_sales.adapters import (
        ApifyActorProvider,
        BYOKApolloProvider,
        BYOKHunterProvider,
        Email1to1Dispatcher,
        FirecrawlJSProfilerAdapter,
        GooglePlacesProvider,
        HubSpotCRMAdapter,
        MetaAdLibraryProvider,
        PoliteWebProfilerAdapter,
        ReacherEmailVerifier,
        WhatsAppOptInAdapter,
        adapter_registry,
        detect_bounce_or_ooo,
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "places.googleapis.com" in url:
            return httpx.Response(
                200,
                json={"places": [{"displayName": {"text": "Delta Construction"}, "websiteUri": "https://delta-c.eg"}]},
            )
        if "api.apify.com" in url:
            return httpx.Response(200, json=[{"title": "Riyadh Builders", "website": "https://riyadh-b.sa", "city": "Riyadh"}])
        if "graph.facebook.com" in url:
            return httpx.Response(200, json={"data": [{"page_name": "Nile Dev", "ad_snapshot_url": "https://fb.com/ad/1"}]})
        if "api.firecrawl.dev" in url:
            return httpx.Response(200, json={"data": {"markdown": "Contact cfo@delta-c.eg", "html": "<div>odoo.define</div>"}})
        if "api.apollo.io" in url:
            return httpx.Response(200, json={"people": [{"name": "Tarek Ali", "title": "CFO", "email": "tarek@delta-c.eg"}]})
        if "api.hunter.io" in url:
            return httpx.Response(200, json={"data": {"emails": [{"value": "ceo@delta-c.eg", "position": "CEO"}]}})
        if "api.hubapi.com" in url:
            return httpx.Response(201, json={"id": "hs-777"})
        if "delta-c.eg" in url:
            return httpx.Response(200, text="<html><body><a href='/careers'>Jobs</a> ceo@delta-c.eg</body></html>")
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    assert len(adapter_registry.list_all()) >= 15
    assert (await GooglePlacesProvider(api_key="gp-k", transport=transport).search("مقاولات"))[0].domain == "delta-c.eg"
    assert (await ApifyActorProvider(api_token="ap-k", transport=transport).search("مقاولات"))[0].domain == "riyadh-b.sa"
    assert (await MetaAdLibraryProvider(access_token="ma-k", transport=transport).search("عقار"))[0].source_provider == "meta_ads_official"

    prof = await PoliteWebProfilerAdapter(transport=transport).profile_company("https://delta-c.eg")
    assert prof.careers_page_found is True
    assert "ceo@delta-c.eg" in prof.discovered_emails

    fc = await FirecrawlJSProfilerAdapter(api_key="fc-k", transport=transport).profile_company("https://delta-c.eg")
    assert fc.detected_erp == "Odoo"
    assert "cfo@delta-c.eg" in fc.discovered_emails

    assert (await BYOKApolloProvider(api_key="ap-k", transport=transport).find_decision_makers("delta-c.eg"))[0]["official_email"] == "tarek@delta-c.eg"
    assert (await BYOKHunterProvider(api_key="hu-k", transport=transport).find_decision_makers("delta-c.eg"))[0]["official_email"] == "ceo@delta-c.eg"
    assert (await ReacherEmailVerifier().verify("info@delta-c.eg"))["status"] == "risky"
    assert (await Email1to1Dispatcher(dry_run=True).send(to_email="cfo@delta-c.eg", subject="Hi", body_text="Hello"))["status"] == "dry_run_logged"
    assert (await WhatsAppOptInAdapter().send(phone="+2010", body_text="Hi", consent_verified=False))["status"] == "blocked_pdpl_no_opt_in"
    assert (await HubSpotCRMAdapter(access_token="hs-k", transport=transport).create_deal(deal_name="Delta", description="Desc"))["external_id"] == "hs-777"
    assert detect_bounce_or_ooo("550 User unknown", "undeliverable", "mailer-daemon@x.com") == "hard_bounce"
    assert detect_bounce_or_ooo("Out of Office", "أنا في إجازة حالياً") == "out_of_office"

    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="ai-sales-settings-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Set Alpha",
                "org_slug": "set-alpha",
                "admin_email": "alpha@set.eg",
                "admin_password": "Password#1234",
                "admin_name": "Admin A",
            },
        )
        tok_a = (
            await client.post("/api/v1/auth/login", json={"email": "alpha@set.eg", "password": "Password#1234", "org_slug": "set-alpha"})
        ).json()["access_token"]
        headers_a = {"Authorization": f"Bearer {tok_a}"}

        await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Set Beta",
                "org_slug": "set-beta",
                "admin_email": "beta@set.eg",
                "admin_password": "Password#1234",
                "admin_name": "Admin B",
            },
        )
        tok_b = (
            await client.post("/api/v1/auth/login", json={"email": "beta@set.eg", "password": "Password#1234", "org_slug": "set-beta"})
        ).json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}

        # Tenant A disables apify & stores encrypted Brave key
        put_resp = await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers_a,
            json={
                "flags": {"feat_paid_discovery_waterfall": True, "feat_channel_whatsapp": False},
                "disabled_adapters": ["apify", "firecrawl"],
                "daily_email_cap": 35,
                "provider_keys": {"brave_api_key": "BSA-secret-123"},
            },
        )
        assert put_resp.status_code == 200
        body_a = put_resp.json()
        assert "apify" in body_a["disabled_adapters"]
        assert body_a["configured_keys"]["brave_api_key"] is True
        assert body_a["daily_email_cap"] == 35

        # Live adapter diagnostics respect Vault & disabled switchboard
        t_brave = (await client.post("/api/v1/ai-sales/settings/test-adapter/brave", headers=headers_a)).json()
        assert t_brave["ok"] is True
        assert t_brave["status"] == "ready"

        t_apify = (await client.post("/api/v1/ai-sales/settings/test-adapter/apify", headers=headers_a)).json()
        assert t_apify["ok"] is False
        assert t_apify["status"] == "disabled"

        # Tenant B remains isolated (sees default cap 20, no apify disabled, no brave key)
        body_b = (await client.get("/api/v1/ai-sales/settings", headers=headers_b)).json()
        assert body_b["disabled_adapters"] == []
        assert body_b["configured_keys"]["brave_api_key"] is False
        assert body_b["daily_email_cap"] == 20


@pytest.mark.asyncio
async def test_db_backed_company_docs_rag_acl_pdpl_approvals_and_cockpit(migrated_test_db: str) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="ai-sales-brain-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Brain Alpha",
                "org_slug": "brain-alpha",
                "admin_email": "alpha@brain.eg",
                "admin_password": "Password#1234",
                "admin_name": "Brain Admin",
            },
        )
        tok_a = (
            await client.post("/api/v1/auth/login", json={"email": "alpha@brain.eg", "password": "Password#1234", "org_slug": "brain-alpha"})
        ).json()["access_token"]
        headers_a = {"Authorization": f"Bearer {tok_a}"}

        await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Brain Beta",
                "org_slug": "brain-beta",
                "admin_email": "beta@brain.eg",
                "admin_password": "Password#1234",
                "admin_name": "Beta Admin",
            },
        )
        tok_b = (
            await client.post("/api/v1/auth/login", json={"email": "beta@brain.eg", "password": "Password#1234", "org_slug": "brain-beta"})
        ).json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}

        # 1. Ingest DB-backed team doc + admin-only secret discount policy
        d1 = await client.post(
            "/api/v1/ai-sales/knowledge",
            headers=headers_a,
            json={
                "title": "Construction_Case_Study.pdf",
                "sector": "construction",
                "visibility": "team",
                "content": "نجحنا في تطبيق Odoo 19 للمقاولات وإدارة المستخلصات ومراكز التكلفة.",
            },
        )
        assert d1.status_code == 201

        d2 = await client.post(
            "/api/v1/ai-sales/knowledge",
            headers=headers_a,
            json={
                "title": "Secret_Discount_Policy.pdf",
                "sector": "general",
                "visibility": "admin_only",
                "content": "الحد الأقصى للخصم التنفيذي السري هو 22% لصفقات Enterprise.",
            },
        )
        assert d2.status_code == 201

        # Pre-Retrieval ACL: sales rep cannot see Secret_Discount_Policy, admin can!
        sales_res = (
            await client.post(
                "/api/v1/ai-sales/knowledge/test",
                headers=headers_a,
                json={"query": "الخصم التنفيذي السري", "test_role": "member"},
            )
        ).json()
        assert all(h["title"] != "Secret_Discount_Policy.pdf" for h in sales_res["hits"])

        admin_res = (
            await client.post(
                "/api/v1/ai-sales/knowledge/test",
                headers=headers_a,
                json={"query": "الخصم التنفيذي السري", "test_role": "admin"},
            )
        ).json()
        assert any(h["title"] == "Secret_Discount_Policy.pdf" for h in admin_res["hits"])

        # 2. PDPL Registry + RLS Isolation
        p1 = await client.post(
            "/api/v1/ai-sales/pdpl",
            headers=headers_a,
            json={"contact_identifier": "blocked@competitor.eg", "channel": "email", "status": "suppressed", "reason": "STOP"},
        )
        assert p1.status_code == 201
        assert len((await client.get("/api/v1/ai-sales/pdpl", headers=headers_a)).json()["entries"]) == 1
        assert (await client.get("/api/v1/ai-sales/pdpl", headers=headers_b)).json()["entries"] == []
        assert (await client.get("/api/v1/ai-sales/knowledge", headers=headers_b)).json()["documents"] == []

        # 3. Website Live Lead Capture -> Pending in Unified Approvals Center -> Approve
        cap = await client.post(
            "/api/v1/ai-sales/inbound/capture",
            headers=headers_a,
            json={
                "company_name": "Nile Towers Contracting",
                "contact_name": "Eng. Ahmed",
                "contact_email": "ahmed@niletowers.eg",
                "message": "نحتاج عرض سعر لنظام مستخلصات المقاولات",
            },
        )
        assert cap.status_code == 201
        lead_id = cap.json()["id"]

        approvals = (await client.get("/api/v1/ai-sales/approvals", headers=headers_a)).json()
        assert approvals["stats"]["pending"] >= 1

        dec = await client.post(
            f"/api/v1/ai-sales/approvals/{lead_id}/decide",
            headers=headers_a,
            json={"decision": "approved", "note": "Verified fit"},
        )
        assert dec.status_code == 200

        # 4. Executive Cockpit & Connectivity Check
        dash = (await client.get("/api/v1/ai-sales/dashboard", headers=headers_a)).json()
        assert dash["total_leads"] >= 1
        assert dash["docs_count"] == 2
        assert dash["acceptance_rate_pct"] == 100.0

        conn = (await client.get("/api/v1/ai-sales/connectivity", headers=headers_a)).json()
        assert conn["postgres_rls_ok"] is True
        assert conn["rag_docs_count"] == 2
