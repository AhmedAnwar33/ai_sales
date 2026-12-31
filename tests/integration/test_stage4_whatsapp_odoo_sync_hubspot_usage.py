"""Integration tests for Stage 4 (NEXT-007): WhatsApp Cloud API & HMAC Webhook, Bidirectional Odoo 19 Sync, HubSpot Push UI, and Tenant Usage Metering."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from framework.runtime.config import Settings
from framework.web.app import create_app


def _sign_meta_payload(raw: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


@pytest.mark.integration
async def test_stage4_whatsapp_webhook_bidirectional_odoo_hubspot_and_usage(
    migrated_test_db: str,
) -> None:
    wa_sent: list[dict[str, Any]] = []
    hubspot_calls: list[dict[str, Any]] = []
    tg_alerts: list[str] = []

    def _ai_sales_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "graph.facebook.com/v21.0/99112233/messages" in url:
            wa_sent.append(json.loads(request.content.decode()))
            return httpx.Response(200, json={"messages": [{"id": "wamid.live.001"}]})
        if "api.hubapi.com/crm/v3/objects/deals" in url:
            hubspot_calls.append(json.loads(request.content.decode()))
            return httpx.Response(201, json={"id": "hs-9991"})
        if "api.telegram.org" in url:
            tg_alerts.append(request.content.decode())
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    odoo_read_rows: list[dict[str, Any]] = []
    next_odoo_id = [19555]

    def _odoo_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/json/2/crm.lead/create" in url:
            oid = next_odoo_id[0]
            next_odoo_id[0] += 1
            return httpx.Response(200, json=[oid])
        if "/json/2/crm.lead/read" in url:
            return httpx.Response(200, json=odoo_read_rows)
        return httpx.Response(404)

    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="stage4-commercial-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_transport = httpx.MockTransport(_ai_sales_handler)
    app.state.odoo_test_transport = httpx.MockTransport(_odoo_handler)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        boot_a = (
            await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Stage4 Alpha",
                    "org_slug": "stage4-alpha",
                    "admin_email": "alpha@stage4.eg",
                    "admin_password": "Password#1234",
                    "admin_name": "Stage4 Admin",
                },
            )
        ).json()
        org_a_id = UUID(boot_a["org_id"])
        tok_a = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "alpha@stage4.eg", "password": "Password#1234", "org_slug": "stage4-alpha"},
            )
        ).json()["access_token"]
        headers_a = {"Authorization": f"Bearer {tok_a}"}

        await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Stage4 Beta",
                "org_slug": "stage4-beta",
                "admin_email": "beta@stage4.eg",
                "admin_password": "Password#1234",
                "admin_name": "Beta Admin",
            },
        )
        tok_b = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "beta@stage4.eg", "password": "Password#1234", "org_slug": "stage4-beta"},
            )
        ).json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}

        # Configure WhatsApp Cloud + HubSpot + Odoo 19 + Telegram in Org A Vault
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers_a,
            json={
                "daily_email_cap": 15,
                "email_dry_run": True,
                "alert_settings": {"telegram_chat_id": "554433", "on_hot_reply": True},
                "provider_keys": {
                    "whatsapp_token": "wa-cloud-token",
                    "whatsapp_phone_number_id": "99112233",
                    "whatsapp_verify_token": "verify-me-2026",
                    "whatsapp_app_secret": "meta-app-secret-xyz",
                    "hubspot_access_token": "hs-token-live",
                    "telegram_bot_token": "tg-token-s4",
                },
                "odoo": {
                    "base_url": "https://odoo19.stage4.example",
                    "database": "stage4_prod",
                    "api_key": "odoo-api-key",
                },
            },
        )

        # Create two leads (Lead 1 with WhatsApp Opt-In, Lead 2 without Opt-In)
        lead1 = (
            await client.post(
                "/api/v1/ai-sales/leads",
                headers=headers_a,
                json={
                    "company_name": "شركة الأفق للمقاولات",
                    "domain": "ofoq-build.eg",
                    "sector": "construction",
                    "country": "EG",
                    "city": "Cairo",
                    "estimated_employees": 150,
                    "signal_text": "مطلوب محاسب مقاولات ومستخلصات",
                },
            )
        ).json()
        await client.post(
            f"/api/v1/ai-sales/leads/{lead1['id']}/decision-makers",
            headers=headers_a,
            json={
                "full_name": "م. كريم حسن",
                "job_title": "CFO",
                "official_email": "karim@ofoq-build.eg",
                "phone": "+201001234567",
                "employer_domain": "ofoq-build.eg",
                "whatsapp_opt_in": True,
            },
        )

        lead2 = (
            await client.post(
                "/api/v1/ai-sales/leads",
                headers=headers_a,
                json={
                    "company_name": "شركة الصفا للتطوير",
                    "domain": "safa-dev.eg",
                    "sector": "real_estate",
                    "country": "EG",
                    "city": "Giza",
                    "estimated_employees": 120,
                    "signal_text": "توسع مشروع جديد",
                },
            )
        ).json()
        await client.post(
            f"/api/v1/ai-sales/leads/{lead2['id']}/decision-makers",
            headers=headers_a,
            json={
                "full_name": "أ. وائل سمير",
                "job_title": "CEO",
                "official_email": "wael@safa-dev.eg",
                "phone": "+201009998877",
                "employer_domain": "safa-dev.eg",
                "whatsapp_opt_in": False,
            },
        )

        # 1. WhatsApp Cloud API live send (strict PDPL Opt-In enforced!)
        wa_ok = await client.post(
            f"/api/v1/ai-sales/leads/{lead1['id']}/outreach",
            headers=headers_a,
            json={"channel": "whatsapp"},
        )
        assert wa_ok.status_code == 201
        assert wa_ok.json()["status"] == "sent"
        assert len(wa_sent) == 1
        assert wa_sent[0]["to"] == "201001234567"

        # 2. WhatsApp Cloud Webhook verification (GET) + HMAC-SHA256 inbound reply (POST)
        bad_verify = await client.get(
            "/api/v1/ai-sales/webhooks/whatsapp/stage4-alpha",
            params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "CHAL-1"},
        )
        assert bad_verify.status_code == 403

        ok_verify = await client.get(
            "/api/v1/ai-sales/webhooks/whatsapp/stage4-alpha",
            params={"hub.mode": "subscribe", "hub.verify_token": "verify-me-2026", "hub.challenge": "CHAL-1"},
        )
        assert ok_verify.status_code == 200
        assert ok_verify.text == "CHAL-1"

        inbound_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "201001234567",
                                        "text": {"body": "مهتم جداً ونريد تحديد اجتماع ديمو هذا الأسبوع"},
                                    },
                                    {
                                        "from": "201009998877",
                                        "text": {"body": "توقف عن التواصل وامسح رقمي"},
                                    },
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        raw_body = json.dumps(inbound_payload, ensure_ascii=False).encode("utf-8")

        forged_wh = await client.post(
            "/api/v1/ai-sales/webhooks/whatsapp/stage4-alpha",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=deadbeef"},
        )
        assert forged_wh.status_code == 403

        valid_sig = _sign_meta_payload(raw_body, "meta-app-secret-xyz")
        ok_wh = await client.post(
            "/api/v1/ai-sales/webhooks/whatsapp/stage4-alpha",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": valid_sig},
        )
        assert ok_wh.status_code == 200
        assert ok_wh.json()["processed"] == 2
        assert len(tg_alerts) >= 1

        lead1_wh = (await client.get(f"/api/v1/ai-sales/leads/{lead1['id']}", headers=headers_a)).json()
        lead2_wh = (await client.get(f"/api/v1/ai-sales/leads/{lead2['id']}", headers=headers_a)).json()
        assert lead1_wh["stage"] == "interested"
        assert lead2_wh["suppressed"] is True
        assert lead2_wh["stage"] == "disqualified"

        # 3. Bidirectional Odoo 19 Sync (Push both leads -> Sync stage/revenue/lost back from Odoo!)
        p1 = (await client.post(f"/api/v1/ai-sales/leads/{lead1['id']}/push-odoo", headers=headers_a)).json()
        p2 = (await client.post(f"/api/v1/ai-sales/leads/{lead2['id']}/push-odoo", headers=headers_a)).json()
        assert p1["odoo_lead_id"] == "19555"
        assert p2["odoo_lead_id"] == "19556"

        odoo_read_rows[:] = [
            {"id": 19555, "name": "Ofoq Won", "probability": 100.0, "expected_revenue": 85000.0, "active": True},
            {"id": 19556, "name": "Safa Lost", "probability": 0.0, "expected_revenue": 10000.0, "active": False},
        ]
        sync_res = (await client.post("/api/v1/ai-sales/odoo/sync-back", headers=headers_a)).json()
        assert sync_res["status"] == "completed"
        assert sync_res["protocol"] == "json2"
        assert sync_res["synced_count"] == 2

        lead1_synced = (await client.get(f"/api/v1/ai-sales/leads/{lead1['id']}", headers=headers_a)).json()
        assert lead1_synced["expected_revenue"] == 85000
        assert lead1_synced["stage"] == "handed_off"
        assert lead1_synced["temperature"] == "hot"

        # Also verify scheduled `ai_sales.odoo_sync` handler on AutomationEngine
        st_status, st_out = await app.state.automation_engine.execute_action(
            org_id=org_a_id,
            actor_id=None,
            action_type="ai_sales.odoo_sync",
            action_config={},
            payload={},
            trigger_name="cron:odoo_sync",
        )
        assert st_status == "succeeded"
        assert st_out["synced_count"] == 2

        # 4. HubSpot Push API + Lead 360° UI Button rendering
        form_html = (await client.get(f"/app/ai-sales/{lead1['id']}", headers=headers_a)).text
        assert f"/app/ai-sales/{lead1['id']}/push-hubspot" in form_html

        hs_res = (await client.post(f"/api/v1/ai-sales/leads/{lead1['id']}/push-hubspot", headers=headers_a)).json()
        assert hs_res["hubspot_deal_id"] == "hs-9991"
        assert hs_res["mode"] == "live_hubspot"
        assert len(hubspot_calls) == 1

        # 5. Tenant Usage & Quota Metering (FORCE RLS isolated!)
        await client.post(f"/api/v1/ai-sales/leads/{lead1['id']}/outreach", headers=headers_a, json={"channel": "email"})
        usage_a = (await client.get("/api/v1/ai-sales/usage", headers=headers_a)).json()
        assert usage_a["total_leads"] == 2
        assert usage_a["emails_today"] == 1
        assert usage_a["daily_email_cap"] == 15
        assert usage_a["daily_email_remaining"] == 14

        usage_b = (await client.get("/api/v1/ai-sales/usage", headers=headers_b)).json()
        assert usage_b["total_leads"] == 0
        assert usage_b["emails_today"] == 0
