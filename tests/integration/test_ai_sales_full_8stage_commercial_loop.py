"""End-to-end integration tests for v2.0.0-sales 8-stage commercial campaign loop."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from framework.ai.llm_gateway import LiteLLMGateway
from framework.kernel.context import OrgContext
from framework.runtime.config import Settings
from framework.runtime.db import tenant_transaction
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME
from modules.ai_sales.brain_service import AISalesBrainService
from modules.ai_sales.models import OutreachMessage
from modules.ai_sales.service import AISalesService
from modules.ai_sales.worker_drip import AISalesSequenceDripWorker


class _RecordingSMTP:
    sent: list[Any] = []

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port

    def __enter__(self) -> _RecordingSMTP:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def starttls(self) -> None:
        return None

    def login(self, _u: str, _p: str) -> None:
        return None

    def send_message(self, msg: Any) -> None:
        self.sent.append(msg)


def _mock_transport(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "overpass" in url:
        return httpx.Response(
            200,
            json={
                "elements": [
                    {
                        "type": "node",
                        "id": 1001,
                        "tags": {
                            "name:ar": "المدينة للمقاولات المتكاملة",
                            "office": "construction",
                            "website": "https://almadina-build.eg",
                            "addr:city": "Cairo",
                        },
                    },
                    {
                        "type": "node",
                        "id": 1002,
                        "tags": {
                            "name:ar": "الدلتا للإنشاءات الهندسية",
                            "office": "construction",
                            "website": "https://delta-infra.eg",
                            "addr:city": "Giza",
                        },
                    },
                ]
            },
        )
    if "almadina-build.eg" in url:
        return httpx.Response(
            200,
            text=(
                "<html><title>المدينة للمقاولات</title><body>"
                "مطلوب محاسب مقاولات ومستخلصات — تواصل عبر cfo@almadina-build.eg"
                "</body></html>"
            ),
            headers={"content-type": "text/html"},
        )
    if "delta-infra.eg" in url:
        return httpx.Response(
            200,
            text=(
                "<html><title>الدلتا للإنشاءات</title><body>"
                "توسع ومشروع جديد بالعاصمة الإدارية — تواصل عبر cfo@delta-infra.eg"
                "</body></html>"
            ),
            headers={"content-type": "text/html"},
        )
    if "api.hubapi.com" in url:
        return httpx.Response(201, json={"id": "HS-98765"})
    return httpx.Response(200, text="<html><title>Company</title><body>Construction ERP</body></html>")


def _fake_dns_lookup(qname: str, rdtype: str) -> list[str]:
    if rdtype == "MX":
        return ["10 mail.microdatatc.com."]
    if qname.startswith("_dmarc."):
        return ["v=DMARC1; p=quarantine"]
    if "_domainkey." in qname:
        return ["v=DKIM1; p=MIGfMA0"]
    return ["v=spf1 include:_spf.google.com ~all"]


async def _fake_llm_completion(_model: str, messages: list[dict[str, str]]) -> tuple[str, dict[str, Any]]:
    user_prompt = " ".join(m.get("content", "") for m in messages)
    if "رسالة متابعة" in user_prompt:
        payload = {
            "subject": "متابعة سريعة بخصوص نظام المقاولات",
            "body": (
                "أهلاً مجدداً فريق الشركة، أتابع معكم رسالتي السابقة بخصوص تطوير المستخلصات "
                "ومراكز التكلفة في قطاع المقاولات. هل يناسبكم عشر دقائق هذا الأسبوع لمراجعة مثال عملي؟"
            ),
        }
    else:
        payload = {
            "subject": "توحيد المستخلصات ومراكز التكلفة للمقاولات",
            "body": (
                "مرحباً فريق الشركة، لاحظنا توسع مشاريعكم في قطاع المقاولات واعتمادكم الحالي على الجداول اليدوية. "
                "نساعد شركات المقاولات على ربط المستخلصات والحسابات بدقة عالية. "
                "هل يناسبكم اجتماع تعريفي قصير مدته عشر دقائق هذا الأسبوع؟"
            ),
        }
    return json.dumps(payload, ensure_ascii=False), {
        "model": "gemini/gemini-2.5-flash",
        "prompt_tokens": 280,
        "completion_tokens": 140,
        "total_tokens": 420,
        "estimated_cost_usd": 0.0012,
    }


@pytest.mark.integration
async def test_full_8stage_commercial_loop_dedup_pdpl_threading_preflight_and_roi(
    migrated_test_db: str,
) -> None:
    _RecordingSMTP.sent.clear()
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="v2-commercial-loop-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_smtp_factory = _RecordingSMTP
    app.state.ai_sales_test_transport = httpx.MockTransport(_mock_transport)
    app.state.ai_sales_test_dns_lookup = _fake_dns_lookup
    app.state.llm_gateway = LiteLLMGateway(cfg=cfg, completion_fn=_fake_llm_completion)

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            slug = f"pilot-{uuid4().hex[:8]}"
            boot = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Commercial Pilot Co",
                    "org_slug": slug,
                    "admin_email": "owner@pilot.eg",
                    "admin_password": "StrongPassword!123",
                    "admin_name": "Pilot Owner",
                },
            )
            assert boot.status_code == 200
            org_id = UUID(boot.json()["org_id"])
            user_id = UUID(boot.json()["user_id"])
            tok_resp = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@pilot.eg", "password": "StrongPassword!123", "org_slug": slug},
            )
            assert tok_resp.status_code == 200
            token = tok_resp.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 1. Configure live SMTP, warmup ramp, public URL, RAG doc, and background worker jobs
            upd_cfg = await client.put(
                "/api/v1/ai-sales/settings",
                headers=headers,
                json={
                    "daily_email_cap": 20,
                    "warmup_daily_increment": 5,
                    "email_dry_run": False,
                    "timezone_name": "Africa/Cairo",
                    "sending_start_hour": 0,
                    "sending_end_hour": 24,
                    "smtp_port": 587,
                    "company_profile": {
                        "public_base_url": "https://sales.microdatatc.com",
                        "domain": "microdatatc.com",
                    },
                    "provider_keys": {
                        "smtp_host": "smtp.microdatatc.com",
                        "smtp_user": "sales@microdatatc.com",
                        "smtp_password": "app-password-secret",
                        "smtp_from_email": "sales@microdatatc.com",
                        "gemini_api_key": "test-gemini-key",
                    },
                },
            )
            assert upd_cfg.status_code == 200
            assert upd_cfg.json()["warmup_daily_increment"] == 5
            assert upd_cfg.json()["warmup_started_at"] != ""

            doc_res = await client.post(
                "/api/v1/ai-sales/knowledge",
                headers=headers,
                json={
                    "title": "Odoo 19 Construction Playbook",
                    "content": "حلول Odoo 19 Enterprise للمقاولات تشمل المستخلصات ومراكز التكلفة والفوترة الإلكترونية.",
                    "sector": "construction",
                    "visibility": "team",
                },
            )
            assert doc_res.status_code == 201

            jobs_res = await client.post("/api/v1/ai-sales/workers/provision-jobs", headers=headers)
            assert jobs_res.status_code == 201

            # 2. Create Copilot Campaign & active sequence
            camp_res = await client.post(
                "/api/v1/ai-sales/studio/campaigns",
                headers=headers,
                json={
                    "name": "حملة المقاولات التجارية Q1",
                    "sector": "construction",
                    "country": "EG",
                    "cities": ["Cairo", "Giza"],
                    "discovery_sources": ["osm_overpass"],
                    "autonomy_mode": "copilot",
                    "workflow_config": {
                        "outreach_channel": "email",
                        "outreach_dry_run": False,
                        "auto_enroll_sequence": True,
                        "crm_provider": "local_only",
                        "min_score_threshold": 40,
                    },
                },
            )
            assert camp_res.status_code == 201
            camp_id = camp_res.json()["id"]

            seq_res = await client.post(
                "/api/v1/ai-sales/sequences",
                headers=headers,
                json={"name": "متابعة المقاولات 0/3/7", "channel": "email", "campaign_id": camp_id},
            )
            assert seq_res.status_code == 201

            # 3. Run #1 -> discovers 2 leads, populates Stage 6 pending approvals
            run1 = await client.post(f"/api/v1/ai-sales/studio/campaigns/{camp_id}/run", headers=headers)
            assert run1.status_code == 201
            r1 = run1.json()
            assert r1["status"] == "waiting_human"
            assert r1["discovered_count"] == 2
            assert r1["skipped_duplicates"] == 0
            assert r1["qualified_count"] >= 1

            # 4. Run #2 -> cross-run domain deduplication skips both existing domains!
            run2 = await client.post(f"/api/v1/ai-sales/studio/campaigns/{camp_id}/run", headers=headers)
            assert run2.status_code == 201
            r2 = run2.json()
            assert r2["discovered_count"] == 0
            assert r2["skipped_duplicates"] == 2

            # 5. Approvals Queue populated automatically by Stage 6!
            approvals = (await client.get("/api/v1/ai-sales/approvals", headers=headers)).json()
            assert approvals["stats"]["pending"] >= 2
            lead_by_dom = {item["domain"]: item["id"] for item in approvals["pending"]}
            almadina_id = lead_by_dom["almadina-build.eg"]
            delta_id = lead_by_dom["delta-infra.eg"]

            # 6. Global PDPL Registry Suppression blocks send_outreach even when lead.suppressed=False!
            pdpl_add = await client.post(
                "/api/v1/ai-sales/pdpl",
                headers=headers,
                json={
                    "contact_identifier": "cfo@delta-infra.eg",
                    "channel": "email",
                    "status": "suppressed",
                    "reason": "Global opt-out registry test",
                },
            )
            assert pdpl_add.status_code == 201
            blocked_send = await client.post(
                f"/api/v1/ai-sales/leads/{delta_id}/outreach",
                headers=headers,
                json={"channel": "email"},
            )
            assert blocked_send.status_code == 422
            assert blocked_send.json()["code"] == "ai_sales.pdpl_blocked"

            # 7. Option A ("Approve & Send") on almadina-build.eg -> dispatches Stage 7 + persists Message-ID + LLM cost
            day0 = datetime(2027, 1, 5, 10, 0, tzinfo=UTC)  # Tuesday 12:00 Cairo (business hours)
            actor = OrgContext(org_id=org_id, user_id=user_id, role="tenant_admin", is_superadmin=False)
            brain = AISalesBrainService(
                app.state.session_factory,
                rag_service=app.state.rag_service,
                event_bus=app.state.event_bus,
                chatter=app.state.chatter_service,
                sequences=app.state.sequence_service,
                auth_service=app.state.auth_service,
                llm_gateway=app.state.llm_gateway,
                smtp_factory=_RecordingSMTP,
                http_transport=app.state.ai_sales_test_transport,
            )
            decision_res = await brain.decide_approval(
                actor=actor,
                lead_id=UUID(almadina_id),
                decision="approved",
                note="مناسب تماماً للعرض",
                mode="approve_and_send",
                now_utc=day0,
            )
            assert decision_res["decision"] == "approved"
            assert decision_res["stage7"]["executed"] is True
            assert decision_res["stage7"]["status"] == "sent"
            first_msg_id = decision_res["stage7"]["provider_message_id"]
            assert first_msg_id.startswith("<") and first_msg_id.endswith(">")
            assert len(_RecordingSMTP.sent) == 1
            first_mime = _RecordingSMTP.sent[0]
            assert first_mime.is_multipart()
            assert "List-Unsubscribe" in first_mime

            # Backdate first message to day0 so Day-3 drip is due at day0 + 4 days
            async with tenant_transaction(org_id, app.state.session_factory) as session:
                first_row = (
                    await session.execute(
                        select(OutreachMessage).where(OutreachMessage.id == UUID(decision_res["stage7"]["outreach_id"]))
                    )
                ).scalar_one()
                first_row.created_at = day0

            # 8. Day-3 Sequence Drip sends threaded follow-up with matching In-Reply-To & References!
            sales_svc = AISalesService(
                app.state.session_factory,
                event_bus=app.state.event_bus,
                chatter=app.state.chatter_service,
                sequences=app.state.sequence_service,
                auth_service=app.state.auth_service,
                llm_gateway=app.state.llm_gateway,
                rag_service=app.state.rag_service,
                smtp_factory=_RecordingSMTP,
                http_transport=app.state.ai_sales_test_transport,
            )
            drip_worker = AISalesSequenceDripWorker(app.state.session_factory, sales_service=sales_svc)
            # Tuesday Jan 5 + 5 days = Sunday Jan 10 (MENA business day & >= Day-3 delay)
            drip_res = await drip_worker.run_org_drip(
                org_id=org_id,
                actor_id=user_id,
                now_utc=day0 + timedelta(days=5),
            )
            assert drip_res["dispatched"] == 1
            assert len(_RecordingSMTP.sent) == 2
            followup_mime = _RecordingSMTP.sent[1]
            assert str(followup_mime["Subject"]).startswith("Re: ")
            assert str(followup_mime["In-Reply-To"]) == first_msg_id
            assert first_msg_id in str(followup_mime["References"])

            # 9. Positive Inbound Reply + Stage 8 Handover
            rep = await client.post(
                f"/api/v1/ai-sales/leads/{almadina_id}/reply",
                headers=headers,
                json={"body": "مهتمين جداً، نود ترتيب اجتماع demo الأسبوع القادم", "channel": "email"},
            )
            assert rep.status_code == 201
            assert rep.json()["classification"]["intent"] == "positive_interest"

            handoff = await client.post(
                f"/api/v1/ai-sales/leads/{almadina_id}/handoff",
                headers=headers,
                json={"summary": "عميل جاهز لعرض Odoo 19 المقاولات"},
            )
            assert handoff.status_code == 200
            assert handoff.json()["stage"] == "handed_off"

            # 10. Preflight Gate & Campaign ROI
            pf_res = await client.get(f"/api/v1/ai-sales/campaigns/{camp_id}/preflight", headers=headers)
            assert pf_res.status_code == 200
            pf = pf_res.json()
            assert pf["ready_to_launch"] is True
            assert pf["blockers"] == []
            assert pf["score"] >= 85
            assert pf["channel"] == "email"

            roi_res = await client.get(f"/api/v1/ai-sales/campaigns/{camp_id}/roi", headers=headers)
            assert roi_res.status_code == 200
            roi = roi_res.json()
            assert roi["discovered"] == 2
            assert roi["skipped_duplicates"] == 2
            assert roi["sent_live"] == 2
            assert roi["replied"] == 1
            assert roi["positive_replies"] == 1
            assert roi["handed_off"] == 1
            assert roi["llm_tokens_used"] >= 840
            assert roi["estimated_cost_usd"] >= 0.0024
            assert roi["reply_rate_pct"] == 50.0


@pytest.mark.integration
async def test_hybrid_auto_approve_bulk_approvals_preflight_blockers_and_web_routes(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="v2-hybrid-bulk-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.ai_sales_test_transport = httpx.MockTransport(_mock_transport)
    app.state.ai_sales_test_dns_lookup = lambda _q, _r: []  # Simulate missing DNS

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            slug = f"hyb-{uuid4().hex[:8]}"
            boot = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_name": "Hybrid Bulk Co",
                    "org_slug": slug,
                    "admin_email": "admin@hybrid.eg",
                    "admin_password": "StrongPassword!123",
                    "admin_name": "Hybrid Admin",
                },
            )
            assert boot.status_code == 200
            tok_resp = await client.post(
                "/api/v1/auth/login",
                json={"email": "admin@hybrid.eg", "password": "StrongPassword!123", "org_slug": slug},
            )
            assert tok_resp.status_code == 200
            token = tok_resp.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 1. Live email without SMTP/DNS/public_base_url triggers Preflight blockers
            await client.put(
                "/api/v1/ai-sales/settings",
                headers=headers,
                json={"email_dry_run": False, "daily_email_cap": 15},
            )
            email_camp = (
                await client.post(
                    "/api/v1/ai-sales/studio/campaigns",
                    headers=headers,
                    json={
                        "name": "حملة غير مكتملة الإعداد",
                        "sector": "construction",
                        "country": "EG",
                        "workflow_config": {"outreach_channel": "email", "outreach_dry_run": False},
                    },
                )
            ).json()
            pf_bad = (await client.get(f"/api/v1/ai-sales/campaigns/{email_camp['id']}/preflight", headers=headers)).json()
            assert pf_bad["ready_to_launch"] is False
            blocker_codes = {b["code"] for b in pf_bad["blockers"]}
            assert "channel_readiness" in blocker_codes
            assert "public_unsubscribe_url" in blocker_codes

            # 2. Channel-agnostic: LinkedIn + local_only campaign passes Preflight without SMTP!
            li_camp = (
                await client.post(
                    "/api/v1/ai-sales/studio/campaigns",
                    headers=headers,
                    json={
                        "name": "حملة لينكدإن محلية",
                        "sector": "construction",
                        "country": "EG",
                        "workflow_config": {
                            "outreach_channel": "linkedin",
                            "outreach_dry_run": True,
                            "crm_provider": "local_only",
                        },
                    },
                )
            ).json()
            pf_li = (await client.get(f"/api/v1/ai-sales/campaigns/{li_camp['id']}/preflight", headers=headers)).json()
            assert pf_li["ready_to_launch"] is True
            assert pf_li["channel"] == "linkedin"

            # 3. Hybrid mode auto-approves high-score leads with verified DM
            await client.put(
                "/api/v1/ai-sales/settings",
                headers=headers,
                json={"email_dry_run": True, "daily_email_cap": 20},
            )
            hyb_camp = (
                await client.post(
                    "/api/v1/ai-sales/studio/campaigns",
                    headers=headers,
                    json={
                        "name": "حملة هجينة تلقائية",
                        "sector": "construction",
                        "country": "EG",
                        "cities": ["Cairo"],
                        "discovery_sources": ["osm_overpass"],
                        "autonomy_mode": "hybrid",
                        "workflow_config": {
                            "hybrid_auto_approve_score": 50,
                            "outreach_channel": "email",
                            "outreach_dry_run": True,
                        },
                    },
                )
            ).json()
            hyb_run = (
                await client.post(f"/api/v1/ai-sales/studio/campaigns/{hyb_camp['id']}/run", headers=headers)
            ).json()
            assert hyb_run["sent_count"] >= 1
            assert hyb_run["current_stage"] == 7
            step_map = {s["stage_number"]: s for s in hyb_run["steps"]}
            assert step_map[6]["status"] == "completed"
            assert step_map[7]["status"] == "completed"

            # 4. Bulk Approvals API (approve_draft + missing UUID graceful handling) + keep 1 pending for Web UI
            lead_a = (
                await client.post(
                    "/api/v1/ai-sales/leads",
                    headers=headers,
                    json={"company_name": "شركة الأفق للمقاولات", "domain": "ofoq.eg", "sector": "construction"},
                )
            ).json()
            lead_b = (
                await client.post(
                    "/api/v1/ai-sales/leads",
                    headers=headers,
                    json={"company_name": "شركة الروابط للبناء", "domain": "rawabet.eg", "sector": "construction"},
                )
            ).json()
            await client.post(
                "/api/v1/ai-sales/inbound/capture",
                headers=headers,
                json={
                    "company_name": "شركة المدار الهندسية",
                    "contact_email": "ceo@almadar.eg",
                    "contact_name": "م. كريم",
                    "message": "نبحث عن ERP للمقاولات",
                },
            )
            bulk_res = await client.post(
                "/api/v1/ai-sales/approvals/bulk-decide",
                headers=headers,
                json={
                    "lead_ids": [lead_a["id"], lead_b["id"], str(uuid4())],
                    "decision": "approved",
                    "mode": "approve_draft",
                    "note": "موافقة جماعية كمسودة",
                },
            )
            assert bulk_res.status_code == 200
            bd = bulk_res.json()
            assert bd["processed"] == 3
            assert bd["succeeded"] == 2
            assert bd["failed"] == 1

            # 5. Push to HubSpot & Rescore + Web session checks (Studio, Approvals bulk, Brain & PDPL)
            hs_res = await client.post(f"/api/v1/ai-sales/leads/{lead_a['id']}/push-hubspot", headers=headers)
            assert hs_res.status_code == 200
            rs_res = await client.post(f"/api/v1/ai-sales/leads/{lead_a['id']}/rescore", headers=headers)
            assert rs_res.status_code == 200

            await client.get("/auth/login")
            csrf_login = client.cookies.get(CSRF_COOKIE_NAME, "")
            login = await client.post(
                "/auth/login",
                data={
                    "org_slug": slug,
                    "email": "admin@hybrid.eg",
                    "password": "StrongPassword!123",
                    "csrf_token": csrf_login,
                },
                headers={"X-CSRF-Token": csrf_login},
                follow_redirects=False,
            )
            assert login.status_code == 303
            web_h = {"X-CSRF-Token": client.cookies.get(CSRF_COOKIE_NAME, csrf_login)}

            studio_page = await client.get("/app/ai-sales-studio")
            assert studio_page.status_code == 200
            assert "campaign-preflight-dialog" in studio_page.text

            approvals_page = await client.get("/app/ai-sales-approvals")
            assert approvals_page.status_code == 200
            assert "/app/ai-sales-approvals/bulk" in approvals_page.text

            settings_page = await client.get("/app/ai-sales-settings?tab=tools")
            assert settings_page.status_code == 200
            assert "warmup_daily_increment" in settings_page.text

            web_h = {"X-CSRF-Token": client.cookies.get(CSRF_COOKIE_NAME, csrf_login)}
            bulk_web = await client.post(
                "/app/ai-sales-approvals/bulk",
                headers=web_h,
                data={"lead_ids": [lead_b["id"]], "decision": "deferred", "note": "تأجيل أسبوع"},
                follow_redirects=False,
            )
            assert bulk_web.status_code == 303

            # Brain Web actions (company profile, doc add/delete, pdpl add/delete)
            cp_web = await client.post(
                "/app/ai-sales-settings/company-profile",
                headers=web_h,
                data={"website_url": "https://almadina-build.eg"},
                follow_redirects=False,
            )
            assert cp_web.status_code == 303
            doc_web = await client.post(
                "/app/ai-sales-settings/docs",
                headers=web_h,
                data={"title": "دليل المبيعات", "sector": "construction", "visibility": "team", "content": "محتوى معتمد للعرض."},
                follow_redirects=False,
            )
            assert doc_web.status_code == 303
            docs_list = (await client.get("/api/v1/ai-sales/knowledge", headers=headers)).json()["documents"]
            assert len(docs_list) >= 1
            del_doc = await client.post(
                f"/app/ai-sales-settings/docs/{docs_list[0]['id']}/delete",
                headers=web_h,
                follow_redirects=False,
            )
            assert del_doc.status_code == 303

            pdpl_web = await client.post(
                "/app/ai-sales-settings/pdpl",
                headers=web_h,
                data={"contact_identifier": "stop@example.eg", "channel": "email", "status": "suppressed", "reason": "opt-out"},
                follow_redirects=False,
            )
            assert pdpl_web.status_code == 303
            pdpl_list = (await client.get("/api/v1/ai-sales/pdpl", headers=headers)).json()["entries"]
            assert len(pdpl_list) >= 1
            del_pdpl = await client.post(
                f"/app/ai-sales-settings/pdpl/{pdpl_list[0]['id']}/delete",
                headers=web_h,
                follow_redirects=False,
            )
            assert del_pdpl.status_code == 303
