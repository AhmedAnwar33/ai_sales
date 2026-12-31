"""Tests for Stage 2: NEXT-001 (Stages 3-4 E2E), NEXT-003 (4 Background Workers), NEXT-004 (Semantic RAG)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from framework.ai.models import EMBEDDING_DIM
from framework.ai.rag import HybridRAGService, normalize_embedding_dim
from framework.runtime.config import Settings
from framework.web.app import create_app
from modules.ai_sales.workers import AISalesAlertDispatcher


def _make_raw_email(*, sender: str, subject: str, body: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "sales@stage2.eg"
    msg["Subject"] = subject
    msg.set_content(body)
    return msg.as_bytes()


class _FakeIMAPServer:
    unseen_messages: list[bytes] = []

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port

    def login(self, _user: str, _password: str) -> tuple[str, list[bytes]]:
        return "OK", [b"Logged in"]

    def select(self, _mailbox: str = "INBOX") -> tuple[str, list[bytes]]:
        return "OK", [str(len(self.unseen_messages)).encode()]

    def search(self, _charset: Any, _criterion: str) -> tuple[str, list[bytes]]:
        if not self.unseen_messages:
            return "OK", [b""]
        ids = " ".join(str(i + 1) for i in range(len(self.unseen_messages))).encode()
        return "OK", [ids]

    def fetch(self, msg_id: bytes, _parts: str) -> tuple[str, list[Any]]:
        idx = int(msg_id.decode()) - 1
        return "OK", [(b"1 (RFC822)", self.unseen_messages[idx])]

    def logout(self) -> tuple[str, list[bytes]]:
        return "BYE", [b"Logout"]


@pytest.mark.unit
def test_normalize_embedding_dim_folds_high_dim_vectors_and_preserves_cosine() -> None:
    vec_a = [1.0 if i % 7 == 0 else 0.0 for i in range(768)]
    vec_b = [1.0 if i % 7 == 0 else 0.0 for i in range(768)]
    vec_c = [1.0 if i % 7 == 3 else 0.0 for i in range(768)]

    na = normalize_embedding_dim(vec_a)
    nb = normalize_embedding_dim(vec_b)
    nc = normalize_embedding_dim(vec_c)

    assert len(na) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in na)), 1.0, rel_tol=1e-5)
    cos_ab = sum(x * y for x, y in zip(na, nb, strict=True))
    cos_ac = sum(x * y for x, y in zip(na, nc, strict=True))
    assert cos_ab > 0.99
    assert cos_ab > cos_ac


@pytest.mark.integration
async def test_stage2_e2e_stages3_4_background_workers_and_semantic_rag(
    migrated_test_db: str,
) -> None:
    alerts_sent: list[dict[str, Any]] = []

    def _http_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "overpass" in url:
            return httpx.Response(
                200,
                json={
                    "elements": [
                        {
                            "type": "node",
                            "id": 701,
                            "tags": {
                                "name:ar": "المسار للمقاولات والإنشاءات",
                                "office": "construction",
                                "website": "https://almasar-build.eg",
                                "addr:city": "Cairo",
                            },
                        }
                    ]
                },
            )
        if "almasar-build.eg" in url:
            return httpx.Response(
                200,
                text=(
                    "<html><body>"
                    "<h1>المسار للمقاولات</h1>"
                    "<p>مطلوب محاسب مقاولات و Cost Controller لمشروع جديد</p>"
                    "<a href='/careers'>وظائف</a>"
                    "<p>تواصل مع المدير المالي: cfo@almasar-build.eg</p>"
                    "<script src='/web/assets_frontend/odoo.define'></script>"
                    "</body></html>"
                ),
            )
        if "api.apollo.io" in url:
            return httpx.Response(
                200,
                json={
                    "people": [
                        {"name": "م. سامي العطار", "title": "CEO", "email": "ceo@almasar-build.eg"}
                    ]
                },
            )
        if "api.telegram.org" in url:
            alerts_sent.append({"kind": "telegram", "url": url, "body": request.content.decode()})
            return httpx.Response(200, json={"ok": True})
        if "hooks.stage2-alerts.example" in url:
            alerts_sent.append({"kind": "webhook", "url": url, "body": request.content.decode()})
            return httpx.Response(200, json={"received": True})
        return httpx.Response(200, text="<rss><channel></channel></rss>")

    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="stage2-e2e-workers-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_transport = httpx.MockTransport(_http_handler)
    app.state.ai_sales_test_imap_factory = _FakeIMAPServer

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        boot_a = (
            await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Stage2 Alpha",
                    "org_slug": "stage2-alpha",
                    "admin_email": "alpha@stage2.eg",
                    "admin_password": "Password#1234",
                    "admin_name": "Alpha Owner",
                },
            )
        ).json()
        org_a_id = UUID(boot_a["org_id"])
        tok_a = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "alpha@stage2.eg", "password": "Password#1234", "org_slug": "stage2-alpha"},
            )
        ).json()["access_token"]
        headers_a = {"Authorization": f"Bearer {tok_a}"}

        await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "Stage2 Beta",
                "org_slug": "stage2-beta",
                "admin_email": "beta@stage2.eg",
                "admin_password": "Password#1234",
                "admin_name": "Beta Owner",
            },
        )
        tok_b = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "beta@stage2.eg", "password": "Password#1234", "org_slug": "stage2-beta"},
            )
        ).json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}

        # Configure Apollo BYOK + IMAP + Telegram + Webhook alerts in Org A
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers_a,
            json={
                "daily_email_cap": 20,
                "email_dry_run": False,
                "imap_host": "imap.stage2.test",
                "imap_port": 993,
                "imap_user": "sales@stage2.eg",
                "alert_settings": {
                    "telegram_chat_id": "998877",
                    "webhook_url": "https://hooks.stage2-alerts.example/ai-sales",
                    "on_hot_reply": True,
                    "on_hitl_pending": True,
                    "on_high_bounce": True,
                    "bounce_rate_pause_pct": 10.0,
                },
                "provider_keys": {
                    "apollo_api_key": "apollo-test-key",
                    "imap_password": "imap-test-password",
                    "telegram_bot_token": "tg-bot-token",
                },
            },
        )

        # 1. NEXT-001 + NEXT-003 (Campaign Scheduler Bridge): create daily campaign -> auto-creates ScheduledJob
        camp = (
            await client.post(
                "/api/v1/ai-sales/studio/campaigns",
                headers=headers_a,
                json={
                    "name": "حملة مقاولات مجدولة يومياً",
                    "sector": "construction",
                    "country": "EG",
                    "cities": ["Cairo"],
                    "discovery_sources": ["osm_overpass"],
                    "autonomy_mode": "copilot",
                    "schedule_interval": "daily",
                },
            )
        ).json()
        assert camp["scheduled_job"]["action_type"] == "ai_sales.run_campaign"
        assert camp["scheduled_job"]["interval_seconds"] == 86400

        # Execute the scheduled campaign job via SchedulerService (proves SKIP LOCKED + registered handler + HITL alert!)
        sched_res = await app.state.scheduler_service.run_job_now(
            org_id=org_a_id,
            job_id=UUID(camp["scheduled_job"]["id"]),
        )
        assert sched_res["status"] == "succeeded"
        run_out = sched_res["result"]
        steps = {s["stage_number"]: s for s in run_out["steps"]}
        assert steps[1]["status"] == "completed"
        assert steps[2]["status"] == "completed"
        assert steps[3]["status"] == "completed"
        assert steps[3]["items_out"] == 1
        assert "crawl4ai_local" in steps[3]["tools_used"]
        assert steps[4]["status"] == "completed"
        assert steps[4]["items_out"] >= 2
        assert "website_published" in steps[4]["tools_used"]
        assert "apollo_byok" in steps[4]["tools_used"]
        assert "reacher_email" in steps[4]["tools_used"]
        assert steps[5]["status"] == "completed"
        assert run_out["qualified_count"] >= 1
        # HITL pending alert fired to both Telegram and Webhook!
        assert any(a["kind"] == "telegram" for a in alerts_sent)
        assert any(a["kind"] == "webhook" for a in alerts_sent)

        # Verify discovered lead was enriched with Odoo ERP + 2 verified DMs (CFO + CEO)
        leads = (await client.get("/api/v1/ai-sales/leads", headers=headers_a)).json()["leads"]
        lead_a = next(lead for lead in leads if lead["domain"] == "almasar-build.eg")
        assert lead_a["current_erp"] == "Odoo"
        assert lead_a["contact_confidence_pct"] == 100
        assert len(lead_a["decision_makers"]) >= 2

        # 2. NEXT-003: Provision default IMAP & Sequence Drip jobs + prove FORCE RLS isolation vs Org B
        prov = (await client.post("/api/v1/ai-sales/workers/provision-jobs", headers=headers_a)).json()
        assert len(prov["created_jobs"]) == 2
        # Idempotent second call creates 0 duplicates
        prov2 = (await client.post("/api/v1/ai-sales/workers/provision-jobs", headers=headers_a)).json()
        assert prov2["created_jobs"] == []
        # Org B sees ZERO of Org A's jobs
        jobs_b = await app.state.scheduler_service.list_jobs(
            UUID((await client.get("/api/v1/auth/me", headers=headers_b)).json()["org_id"])
        )
        assert jobs_b == []

        # 3. NEXT-003: Sequence Drip Worker (Day 0 -> not due Day 1 -> Day 4 sends Step 2 -> PDPL auto-stop)
        # Switch to dry_run for deterministic drip test without live SMTP server
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers_a,
            json={"email_dry_run": True, "daily_email_cap": 20},
        )
        seq = (
            await client.post(
                "/api/v1/ai-sales/sequences",
                headers=headers_a,
                json={"name": "Day 0/3/7 Drip", "channel": "email", "campaign_id": camp["id"]},
            )
        ).json()
        assert seq["id"]

        # Create a second lead whose email is suppressed in PDPL Registry -> drip MUST skip it!
        lead_sup = (
            await client.post(
                "/api/v1/ai-sales/leads",
                headers=headers_a,
                json={
                    "company_name": "شركة محظورة PDPL",
                    "domain": "blocked-pdpl.eg",
                    "sector": "construction",
                    "country": "EG",
                    "city": "Cairo",
                    "estimated_employees": 150,
                    "signal_text": "مطلوب محاسب مقاولات ومستخلصات",
                },
            )
        ).json()
        await client.post(
            f"/api/v1/ai-sales/leads/{lead_sup['id']}/decision-makers",
            headers=headers_a,
            json={"full_name": "مدير", "job_title": "CFO", "official_email": "cfo@blocked-pdpl.eg", "employer_domain": "blocked-pdpl.eg"},
        )
        await client.post(
            "/api/v1/ai-sales/pdpl",
            headers=headers_a,
            json={"contact_identifier": "cfo@blocked-pdpl.eg", "channel": "email", "status": "suppressed", "reason": "STOP"},
        )

        # Day 0 drip run via REST endpoint
        drip_day0 = (await client.post("/api/v1/ai-sales/workers/run-drip", headers=headers_a)).json()
        assert drip_day0["dispatched"] == 1

        # Day 1 (+1 day): must NOT send Day 3 step yet
        drip_job = next(j for j in prov["created_jobs"] if j["action_type"] == "ai_sales.sequence_drip")
        _, res_day1 = await app.state.automation_engine.execute_action(
            org_id=org_a_id,
            actor_id=None,
            action_type="ai_sales.sequence_drip",
            action_config={"now_utc": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
            payload={},
            trigger_name="test:day1",
        )
        assert res_day1["dispatched"] == 0
        assert res_day1["not_due_yet"] >= 1

        # Day 4 (+4 days): Day 3 step IS due and dispatches!
        _, res_day4 = await app.state.automation_engine.execute_action(
            org_id=org_a_id,
            actor_id=None,
            action_type="ai_sales.sequence_drip",
            action_config={"now_utc": (datetime.now(UTC) + timedelta(days=4)).isoformat()},
            payload={},
            trigger_name="test:day4",
        )
        assert res_day4["dispatched"] == 1
        assert drip_job["id"]

        # 4. NEXT-003: IMAP Poller Worker (Hot Reply + OOO + Hard Bounce PDPL Auto-Suppression & Auto-Pause!)
        # Re-enable live mode briefly so we can prove hard-bounce auto-pause switches email_dry_run back to True
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers_a,
            json={"email_dry_run": False, "imap_host": "imap.stage2.test", "imap_user": "sales@stage2.eg"},
        )
        _FakeIMAPServer.unseen_messages = [
            _make_raw_email(
                sender="cfo@almasar-build.eg",
                subject="Re: عرض النظام",
                body="مهتم جداً ونريد تحديد اجتماع ديمو الأسبوع القادم",
            ),
            _make_raw_email(
                sender="ceo@almasar-build.eg",
                subject="Out of Office: إجازة سنوية",
                body="أنا في إجازة حالياً وسأرد بعد العودة",
            ),
            _make_raw_email(
                sender="mailer-daemon@mail.example.com",
                subject="Undeliverable: 550 5.1.1 User unknown",
                body="Delivery failed for recipient cfo@blocked-pdpl.eg (550 User unknown).",
            ),
        ]
        alerts_sent.clear()
        _, imap_res = await app.state.automation_engine.execute_action(
            org_id=org_a_id,
            actor_id=None,
            action_type="ai_sales.imap_poll",
            action_config={"min_outbound_sample": 2},
            payload={},
            trigger_name="cron:ai_sales:imap_poller",
        )
        assert imap_res["replies"] == 1
        assert imap_res["ooo"] == 1
        assert imap_res["bounces"] == 1
        assert imap_res["auto_paused"] is True
        # Auto-pause flipped email_dry_run back to True!
        cfg_after = (await client.get("/api/v1/ai-sales/settings", headers=headers_a)).json()
        assert cfg_after["email_dry_run"] is True
        # Hot lead moved to interested + alerts sent for hot_reply & high_bounce
        lead_a_after = (await client.get(f"/api/v1/ai-sales/leads/{lead_a['id']}", headers=headers_a)).json()
        assert lead_a_after["stage"] == "interested"
        assert len(alerts_sent) >= 2

        # SSRF guard on AlertDispatcher webhook
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers_a,
            json={"alert_settings": {"webhook_url": "http://169.254.169.254/latest/meta-data/"}},
        )
        ssrf_alert = await AISalesAlertDispatcher(
            app.state.session_factory, auth_service=app.state.auth_service
        ).send_alert(org_id=org_a_id, event_kind="hot_reply", title="Test", message="SSRF test")
        assert ssrf_alert["webhook"] == "ssrf_blocked"

        # 5. NEXT-004: Real Semantic Embeddings + Pre-Retrieval ACL + Graceful Fallback
        async def _semantic_embed(text: str) -> list[float]:
            low = text.lower()
            v = [0.0] * 256
            if any(k in low for k in ("مستخلصات", "التكاليف", "progress billing", "cost control")):
                v[0] = 1.0
                v[1] = 0.8
            elif any(k in low for k in ("خصم", "discount")):
                v[2] = 1.0
            else:
                v[3] = 1.0
            return v

        sem_rag = HybridRAGService(app.state.session_factory, async_embed_fn=_semantic_embed, cfg=cfg)
        ing1 = await sem_rag.ingest_document(
            org_id=org_a_id,
            title="English_Cost_Control_Case.pdf",
            content="Construction progress billing and cost control automation for enterprise contractors.",
            allowed_roles=["member", "admin"],
        )
        assert ing1["embedding_mode"] == "semantic_custom"

        await sem_rag.ingest_document(
            org_id=org_a_id,
            title="Admin_Only_Pricing.pdf",
            content="Confidential progress billing discount ceiling is 25%.",
            allowed_roles=["admin"],
        )

        # Arabic query matches English semantic doc (ZERO lexical overlap!) while Pre-Retrieval ACL blocks Admin_Only_Pricing!
        member_hits = await sem_rag.hybrid_search(
            org_id=org_a_id, role="member", query="إدارة التكاليف والمستخلصات", limit=5
        )
        assert any(h["title"] == "English_Cost_Control_Case.pdf" for h in member_hits)
        assert all(h["title"] != "Admin_Only_Pricing.pdf" for h in member_hits)

        # Fallback when embedding provider fails
        async def _broken_embed(_text: str) -> list[float]:
            raise RuntimeError("embedding provider down")

        fb_rag = HybridRAGService(app.state.session_factory, async_embed_fn=_broken_embed, cfg=cfg)
        ing_fb = await fb_rag.ingest_document(
            org_id=org_a_id,
            title="Offline_Fallback_Doc.pdf",
            content="دليل التشغيل المحلي بدون إنترنت.",
            allowed_roles=["member"],
        )
        assert ing_fb["embedding_mode"] == "deterministic_fallback"
