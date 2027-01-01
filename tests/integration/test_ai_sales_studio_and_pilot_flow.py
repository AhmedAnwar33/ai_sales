from __future__ import annotations

from uuid import UUID, uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from framework.runtime.config import get_settings
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME
from scripts.pilot_campaign_metrics import collect_pilot_metrics


async def _setup_web_and_api_admin(client: AsyncClient) -> tuple[str, dict[str, str], str]:
    tag = uuid4().hex[:6]
    slug = f"ais-web-{tag}"
    email = f"admin-{tag}@aisales.local"
    pw = "Password#2027"

    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"AI Sales Pilot {tag}",
            "admin_email": email,
            "admin_name": "Sales Pilot Admin",
            "admin_password": pw,
            "default_locale": "ar",
        },
    )
    assert boot.status_code == 200, boot.text

    tok = await client.post("/api/v1/auth/login", json={"email": email, "password": pw, "org_slug": slug})
    assert tok.status_code == 200
    hdr = {"Authorization": f"Bearer {tok.json()['access_token']}"}

    await client.get("/auth/login")
    csrf = client.cookies.get(CSRF_COOKIE_NAME, "")
    wlogin = await client.post(
        "/auth/login",
        data={"email": email, "password": pw, "org_slug": slug, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert wlogin.status_code == 303
    return slug, hdr, csrf


@pytest.mark.integration
async def test_ai_sales_studio_web_routes_campaigns_templates_lookalike_and_sequences(
    migrated_test_db: str,
) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    app.state.ai_sales_test_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, text="<html><title>Test Co</title><body>Odoo ERP مقاولات</body></html>")
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", follow_redirects=False) as client:
            slug, hdr, csrf = await _setup_web_and_api_admin(client)

            # 1) GET Studio page (empty -> opens builder)
            page = await client.get("/app/ai-sales-studio")
            assert page.status_code == 200

            # 2) Import website ICP via Web route
            imp = await client.post(
                "/app/ai-sales-studio/import-website",
                headers={"X-CSRF-Token": csrf},
                data={"website_url": "https://example.org"},
            )
            assert imp.status_code == 200

            # 3) Create campaign via Web form, then update it, then run it
            c_post = await client.post(
                "/app/ai-sales-studio/campaigns",
                headers={"X-CSRF-Token": csrf, "HX-Request": "true"},
                data={
                    "name": "حملة المقاولات التجريبية",
                    "sector": "construction",
                    "country": "EG",
                    "cities": "Cairo, Giza",
                    "keywords": "محاسب مقاولات, مستخلصات",
                    "target_roles": "CFO, CEO",
                    "autonomy_mode": "copilot",
                    "schedule_interval": "manual",
                    "run_now": "1",
                },
            )
            assert c_post.status_code == 204
            assert c_post.headers["hx-redirect"] == "/app/ai-sales-studio?tab=runs"

            # Fetch created campaign ID & test edit/update flow
            summary_page = await client.get("/app/ai-sales-studio?tab=campaigns")
            assert summary_page.status_code == 200
            camps = (await client.get("/api/v1/ai-sales/campaigns", headers=hdr)).json()["campaigns"]
            assert len(camps) >= 1
            camp_id = camps[0]["id"]

            upd_post = await client.post(
                "/app/ai-sales-studio/campaigns",
                headers={"X-CSRF-Token": csrf},
                data={
                    "campaign_id": camp_id,
                    "name": "حملة المقاولات المحدثة",
                    "sector": "construction",
                    "country": "EG",
                    "cities": "Cairo",
                    "autonomy_mode": "hybrid",
                    "run_now": "0",
                },
            )
            assert upd_post.status_code == 303

            # 4) Run campaign directly, launch template & lookalike via Web routes
            run_web = await client.post(
                f"/app/ai-sales-studio/campaigns/{camp_id}/run",
                headers={"X-CSRF-Token": csrf},
            )
            assert run_web.status_code == 303

            tpl_web = await client.post(
                "/app/ai-sales-studio/templates/construction_eg_odoo",
                headers={"X-CSRF-Token": csrf},
            )
            assert tpl_web.status_code == 303

            look_web = await client.post(
                "/app/ai-sales-studio/lookalike",
                headers={"X-CSRF-Token": csrf},
            )
            assert look_web.status_code == 303

            # 5) Create & enroll sequence via Web routes
            seq_post = await client.post(
                "/app/ai-sales-studio/sequences",
                headers={"X-CSRF-Token": csrf},
                data={"name": "متابعة العملاء المؤهلين", "channel": "email"},
            )
            assert seq_post.status_code == 303
            seqs = (await client.get("/api/v1/ai-sales/sequences", headers=hdr)).json()["sequences"]
            assert len(seqs) >= 1
            enr_post = await client.post(
                f"/app/ai-sales-studio/sequences/{seqs[0]['id']}/enroll",
                headers={"X-CSRF-Token": csrf},
            )
            assert enr_post.status_code == 303

            # 6) Collect pilot metrics scorecard for this org
            metrics = await collect_pilot_metrics(get_settings(), org_slug=slug)
            assert len(metrics) == 1
            assert metrics[0]["campaigns"] >= 3
            assert metrics[0]["workflow_runs"] >= 3
            assert metrics[0]["total_leads"] >= 1
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_ai_sales_settings_inbox_and_lead_web_actions(
    migrated_test_db: str,
) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    app.state.ai_sales_test_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"id": "HS-999"})
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", follow_redirects=False) as client:
            _slug, hdr, csrf = await _setup_web_and_api_admin(client)

            # 1) Settings page GET + full save + vault key save + live adapter test
            st_page = await client.get("/app/ai-sales-settings?tab=tools")
            assert st_page.status_code == 200

            st_save = await client.post(
                "/app/ai-sales-settings",
                headers={"X-CSRF-Token": csrf},
                data={
                    "return_tab": "features",
                    "feat_autonomy_mode": "copilot",
                    "daily_email_cap": "35",
                    "email_dry_run": "1",
                    "timezone_name": "Africa/Cairo",
                    "sending_start_hour": "9",
                    "sending_end_hour": "17",
                    "smtp_port": "587",
                    "imap_port": "993",
                    "enabled_adapters": ["osm_overpass", "mena_portals", "email_1to1", "hubspot"],
                },
            )
            assert st_save.status_code == 303

            vault_save = await client.post(
                "/app/ai-sales-settings/vault-key",
                headers={"X-CSRF-Token": csrf},
                data={"secret_field": "hubspot_access_token", "secret_value": "pat-test-token-123"},
            )
            assert vault_save.status_code == 303

            vault_odoo = await client.post(
                "/app/ai-sales-settings/vault-key",
                headers={"X-CSRF-Token": csrf},
                data={
                    "secret_field": "odoo_connection",
                    "odoo_base_url": "https://odoo.demo.local",
                    "odoo_database": "demo_odoo",
                    "odoo_username": "admin",
                    "odoo_api_key": "odoo-key-123",
                },
            )
            assert vault_odoo.status_code == 303

            test_adp = await client.post(
                "/app/ai-sales-settings/test-adapter/local_only",
                headers={"X-CSRF-Token": csrf},
            )
            assert test_adp.status_code == 200

            # 2) Create lead, send LinkedIn & blocked WhatsApp outreach, test inbox & lead web actions
            lead_res = await client.post(
                "/api/v1/ai-sales/leads",
                headers=hdr,
                json={
                    "company_name": "شركة دلتا للتطوير",
                    "domain": "delta-dev.eg",
                    "sector": "construction",
                    "country": "EG",
                    "signal_text": "نحتاج برنامج ERP ومستخلصات مقاولات بدل الاكسل",
                },
            )
            assert lead_res.status_code == 201
            lead_id = lead_res.json()["id"]

            # LinkedIn assisted outreach succeeds
            li_out = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/outreach",
                headers=hdr,
                json={"channel": "linkedin"},
            )
            assert li_out.status_code == 201
            assert li_out.json()["status"] == "queued_for_human_send"

            # WhatsApp without opt-in is blocked by PDPL (422)
            wa_blocked = await client.post(
                f"/api/v1/ai-sales/leads/{lead_id}/outreach",
                headers=hdr,
                json={"channel": "whatsapp"},
            )
            assert wa_blocked.status_code == 422

            # Inbox web page + process inbound reply via Web form
            inbox_page = await client.get("/app/ai-sales-inbox")
            assert inbox_page.status_code == 200

            rep_post = await client.post(
                "/app/ai-sales-inbox/reply",
                headers={"X-CSRF-Token": csrf},
                data={"lead_id": lead_id, "channel": "email", "body": "نعم مهتمين جداً بموعد عرض للنظام"},
            )
            assert rep_post.status_code == 303

            # Lead web actions: rescore, push-hubspot, handoff
            assert (await client.post(f"/app/ai-sales/{lead_id}/rescore", headers={"X-CSRF-Token": csrf})).status_code == 303
            assert (await client.post(f"/app/ai-sales/{lead_id}/push-hubspot", headers={"X-CSRF-Token": csrf})).status_code == 303
            assert (await client.post(f"/app/ai-sales/{lead_id}/handoff", headers={"X-CSRF-Token": csrf})).status_code == 303

            # Invalid UUID returns 400 cleanly
            assert (await client.post("/api/v1/ai-sales/leads/not-a-uuid/rescore", headers=hdr)).status_code == 400
            # Unknown sequence enroll returns 404
            assert (await client.post(f"/api/v1/ai-sales/sequences/{UUID(int=999)}/enroll", headers=hdr)).status_code == 404
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
