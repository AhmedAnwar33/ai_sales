"""Integration tests for Stage 1 (HONEST-001, HONEST-002, HONEST-003, SEC-001)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from framework.ai.llm_gateway import LiteLLMGateway
from framework.kernel.context import OrgContext
from framework.runtime.config import Settings
from framework.web.app import create_app
from modules.ai_sales.service import AISalesService


class _FakeSMTPServer:
    sent_messages: list[dict[str, Any]] = []
    should_fail: bool = False

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.started_tls = False
        self.logged_in: tuple[str, str] | None = None

    def __enter__(self) -> _FakeSMTPServer:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def starttls(self) -> None:
        self.started_tls = True

    def login(self, user: str, password: str) -> None:
        self.logged_in = (user, password)

    def send_message(self, msg: Any) -> None:
        if self.should_fail:
            raise RuntimeError("SMTP 554 relay rejected")
        plain_part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
        self.sent_messages.append(
            {
                "host": self.host,
                "port": self.port,
                "to": str(msg["To"]),
                "from": str(msg["From"]),
                "subject": str(msg["Subject"]),
                "body": plain_part.get_content() if plain_part is not None else "",
                "started_tls": self.started_tls,
                "logged_in": self.logged_in,
            }
        )


@pytest.mark.integration
async def test_stage1_honest_workflow_real_smtp_caps_llm_rag_and_security(
    migrated_test_db: str,
) -> None:
    _FakeSMTPServer.sent_messages.clear()
    _FakeSMTPServer.should_fail = False

    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="stage1-honesty-security-secret-0123456789-abcdef",
        enable_scheduler=False,
        auth_login_max_attempts=3,
        auth_login_lockout_seconds=120,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_smtp_factory = _FakeSMTPServer
    app.state.ai_sales_test_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "elements": [
                    {
                        "type": "node",
                        "id": 901,
                        "tags": {
                            "name:ar": "مستشفى النور التخصصي",
                            "office": "healthcare",
                            "website": "https://alnoor-med.eg",
                            "addr:city": "Cairo",
                        },
                    }
                ]
            },
        )
        if "overpass" in str(req.url)
        else httpx.Response(200, text="<rss><channel></channel></rss>")
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        boot = (
            await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Stage1 Corp",
                    "org_slug": "stage1-corp",
                    "admin_email": "owner@stage1.eg",
                    "admin_password": "Password#1234",
                    "admin_name": "Stage1 Owner",
                },
            )
        ).json()
        org_id = UUID(boot["org_id"])
        user_id = UUID(boot["user_id"])

        # 1. SEC-001: Login brute-force rate limiting on API & Web login (HTTP 429 + Retry-After)
        for _ in range(3):
            bad = await client.post(
                "/api/v1/auth/login",
                json={"email": "victim@stage1.eg", "password": "WrongPassword!", "org_slug": "stage1-corp"},
            )
            assert bad.status_code == 401
        locked = await client.post(
            "/api/v1/auth/login",
            json={"email": "victim@stage1.eg", "password": "WrongPassword!", "org_slug": "stage1-corp"},
        )
        assert locked.status_code == 429
        assert locked.json()["code"] == "auth.rate_limited"
        assert "retry-after" in {k.lower() for k in locked.headers}

        # Web login form also returns HTTP 429 + Retry-After for the locked account
        web_page = await client.get("/auth/login")
        csrf_tok = web_page.cookies.get("aifw_csrf_token", "")
        web_locked = await client.post(
            "/auth/login",
            data={"email": "victim@stage1.eg", "password": "WrongPassword!", "csrf_token": csrf_tok},
            headers={"X-CSRF-Token": csrf_tok},
        )
        assert web_locked.status_code == 429
        assert "retry-after" in {k.lower() for k in web_locked.headers}

        # Valid owner login still succeeds (separate email bucket)
        tok = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@stage1.eg", "password": "Password#1234", "org_slug": "stage1-corp"},
            )
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # 2. SEC-001: SSRF blocked on import-website AND Odoo live probe
        ssrf_imp = await client.post(
            "/api/v1/ai-sales/studio/import-website",
            headers=headers,
            json={"website_url": "http://169.254.169.254/computeMetadata/v1/"},
        )
        assert ssrf_imp.status_code == 200
        assert ssrf_imp.json()["ok"] is False
        assert ssrf_imp.json()["error"] == "ssrf_blocked"

        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers,
            json={"odoo": {"base_url": "http://169.254.169.254", "database": "prod", "api_key": "k"}},
        )
        ssrf_odoo = await client.post(
            "/api/v1/ai-sales/settings/test-adapter/odoo19_enterprise",
            headers=headers,
        )
        assert ssrf_odoo.status_code == 200
        assert ssrf_odoo.json()["ok"] is False
        assert ssrf_odoo.json()["status"] == "ssrf_blocked"

        # 3. HONEST-001: Hybrid (non-copilot) workflow NEVER marks unwired stages (3,4,7,8) as completed
        camp = (
            await client.post(
                "/api/v1/ai-sales/studio/campaigns",
                headers=headers,
                json={
                    "name": "حملة رعاية صحية",
                    "sector": "healthcare",
                    "country": "EG",
                    "cities": ["Cairo"],
                    "discovery_sources": ["osm_overpass"],
                    "autonomy_mode": "hybrid",
                },
            )
        ).json()
        run = (
            await client.post(
                f"/api/v1/ai-sales/studio/campaigns/{camp['id']}/run",
                headers=headers,
            )
        ).json()
        assert run["status"] == "partial"
        assert run["current_stage"] == 5
        step_by_num = {s["stage_number"]: s for s in run["steps"]}
        assert step_by_num[1]["status"] == "completed"
        assert step_by_num[2]["status"] == "completed"
        assert step_by_num[3]["status"] == "completed"
        assert step_by_num[4]["status"] == "completed"
        assert step_by_num[5]["status"] == "completed"
        assert step_by_num[6]["status"] == "skipped"
        assert step_by_num[7]["status"] == "not_configured"
        assert step_by_num[7]["duration_ms"] == 0
        assert step_by_num[8]["status"] == "not_configured"
        assert step_by_num[8]["duration_ms"] == 0

        # 4. HONEST-002: Create a healthcare lead + verify sector-agnostic template (no hardcoded contracting!)
        lead = (
            await client.post(
                "/api/v1/ai-sales/leads",
                headers=headers,
                json={
                    "company_name": "مستشفى النور التخصصي",
                    "domain": "alnoor-med.eg",
                    "sector": "healthcare",
                    "country": "EG",
                    "city": "Cairo",
                    "estimated_employees": 200,
                    "current_erp": "Excel",
                    "signal_text": "توسع فرع جديد وتوظيف مدير مالي",
                },
            )
        ).json()
        await client.post(
            f"/api/v1/ai-sales/leads/{lead['id']}/decision-makers",
            headers=headers,
            json={
                "full_name": "د. طارق سالم",
                "job_title": "CFO",
                "official_email": "cfo@alnoor-med.eg",
                "employer_domain": "alnoor-med.eg",
            },
        )

        # Dry-run outreach (default email_dry_run=True): status == dry_run_logged, 0 SMTP calls, no المقاولات
        dry_msg = (
            await client.post(
                f"/api/v1/ai-sales/leads/{lead['id']}/outreach",
                headers=headers,
                json={"channel": "email"},
            )
        ).json()
        assert dry_msg["status"] == "dry_run_logged"
        assert dry_msg["draft_source"] == "sector_template"
        assert "المقاولات" not in dry_msg["body"]
        assert "الرعاية الصحية" in dry_msg["body"]
        assert len(_FakeSMTPServer.sent_messages) == 0

        # 5. HONEST-002: Configure live SMTP + daily_email_cap=2 + RAG doc + LiteLLM drafting
        await client.post(
            "/api/v1/ai-sales/knowledge",
            headers=headers,
            json={
                "title": "Healthcare_ERP_Case.pdf",
                "sector": "healthcare",
                "visibility": "team",
                "content": "خفضنا وقت إغلاق الحسابات الشهرية في المستشفيات بنسبة 40% عبر الربط المالي الموحد.",
            },
        )
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers,
            json={
                "daily_email_cap": 2,
                "email_dry_run": False,
                "timezone_name": "Africa/Cairo",
                "sending_start_hour": 9,
                "sending_end_hour": 17,
                "provider_keys": {
                    "smtp_host": "smtp.stage1.test",
                    "smtp_user": "sales@stage1.eg",
                    "smtp_password": "smtp-secret-password",
                    "smtp_from_email": "sales@stage1.eg",
                },
            },
        )

        async def _fake_llm(_model: str, messages: list[dict[str, str]]) -> tuple[str, dict[str, Any]]:
            # Verify RAG context was injected into the prompt
            joined = "\n".join(m["content"] for m in messages)
            assert "40%" in joined
            payload = {
                "subject": "توحيد الإغلاق المالي في مستشفى النور التخصصي",
                "body": (
                    "مرحباً د. طارق وفريق مستشفى النور التخصصي، لاحظنا توسعكم في قطاع الرعاية الصحية واعتمادكم على Excel. "
                    "ساعدنا مستشفيات مماثلة على خفض وقت الإغلاق المالي الشهري بنسبة أربعين بالمائة بدقة عالية. "
                    "هل يناسبكم اجتماع تعريفي قصير لمدة عشر دقائق هذا الأسبوع لاستعراض تجربة عملية مناسبة لكم؟"
                ),
            }
            return json.dumps(payload, ensure_ascii=False), {"total_tokens": 90, "estimated_cost_usd": 0.0002}

        svc = AISalesService(
            app.state.session_factory,
            event_bus=app.state.event_bus,
            chatter=app.state.chatter_service,
            sequences=app.state.sequence_service,
            agent_runtime=app.state.agent_runtime,
            auth_service=app.state.auth_service,
            llm_gateway=LiteLLMGateway(cfg=cfg, completion_fn=_fake_llm),
            rag_service=app.state.rag_service,
            smtp_factory=_FakeSMTPServer,
        )
        actor = OrgContext(org_id=org_id, user_id=user_id, role="tenant_admin", is_superadmin=True)

        # Outside business hours (Friday 10:00 UTC) must be blocked in live mode!
        with pytest.raises(Exception) as bh_exc:
            await svc.send_outreach(
                actor=actor,
                lead_id=UUID(lead["id"]),
                channel="email",
                now_utc=datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
            )
        assert "ai_sales.outside_business_hours" in str(bh_exc.value)

        # Inside business hours (Monday 10:00 UTC -> 12:00 Cairo): real SMTP send + LiteLLM+RAG draft!
        monday_noon = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
        live_msg = await svc.send_outreach(
            actor=actor,
            lead_id=UUID(lead["id"]),
            channel="email",
            now_utc=monday_noon,
        )
        assert live_msg["status"] == "sent"
        assert live_msg["draft_source"] == "litellm_rag"
        assert len(_FakeSMTPServer.sent_messages) == 1
        assert _FakeSMTPServer.sent_messages[0]["to"] == "cfo@alnoor-med.eg"
        assert _FakeSMTPServer.sent_messages[0]["started_tls"] is True
        assert _FakeSMTPServer.sent_messages[0]["logged_in"] == ("sales@stage1.eg", "smtp-secret-password")
        lead_after = (await client.get(f"/api/v1/ai-sales/leads/{lead['id']}", headers=headers)).json()
        assert lead_after["stage"] == "outreach_sent"

        # Daily cap reached (1 dry_run + 1 sent == cap 2) -> 3rd email blocked with HTTP 429!
        with pytest.raises(Exception) as cap_exc:
            await svc.send_outreach(
                actor=actor,
                lead_id=UUID(lead["id"]),
                channel="email",
                now_utc=monday_noon,
            )
        assert "ai_sales.daily_email_cap_reached" in str(cap_exc.value)

        # SMTP failure -> raises 502 (ai_sales.smtp_send_failed) and persists failed status in DB
        await client.put(
            "/api/v1/ai-sales/settings",
            headers=headers,
            json={
                "daily_email_cap": 5,
                "email_dry_run": False,
                "timezone_name": "Africa/Cairo",
                "sending_start_hour": 9,
                "sending_end_hour": 17,
            },
        )
        _FakeSMTPServer.should_fail = True
        try:
            with pytest.raises(Exception) as smtp_exc:
                await svc.send_outreach(
                    actor=actor,
                    lead_id=UUID(lead["id"]),
                    channel="email",
                    now_utc=monday_noon,
                )
            assert "ai_sales.smtp_send_failed" in str(smtp_exc.value)
        finally:
            _FakeSMTPServer.should_fail = False
        inbox_after = (await client.get("/api/v1/ai-sales/inbox", headers=headers)).json()["messages"]
        assert any(m["status"] == "failed" for m in inbox_after)
