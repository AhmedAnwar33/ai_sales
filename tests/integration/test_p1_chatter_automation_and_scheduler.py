from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import update

from framework.ai.automation import compute_next_run, matches_condition
from framework.runtime.automation_models import ScheduledJob
from framework.runtime.config import Settings
from framework.runtime.db import tenant_transaction
from framework.web.app import create_app


@pytest.mark.unit
def test_automation_condition_matcher_and_cron_calculator() -> None:
    payload = {"to_stage": "qualified", "from_stage": "lead", "meta": {"score": 90}}
    assert matches_condition(payload, {}) is True
    assert matches_condition(payload, {"to_stage": "qualified"}) is True
    assert matches_condition(payload, {"to_stage": {"$in": ["qualified", "customer"]}}) is True
    assert matches_condition(payload, {"from_stage": {"$ne": "customer"}}) is True
    assert matches_condition(payload, {"meta.score": 90}) is True
    assert matches_condition(payload, {"to_stage": "customer"}) is False

    base = datetime(2026, 12, 29, 8, 30, tzinfo=UTC)
    nxt_cron = compute_next_run(schedule_type="cron", interval_seconds=300, cron_expr="0 9 * * *", now=base)
    assert nxt_cron.hour == 9 and nxt_cron.minute == 0
    nxt_int = compute_next_run(schedule_type="interval", interval_seconds=120, cron_expr="", now=base)
    assert nxt_int == base + timedelta(seconds=120)


@pytest.mark.integration
async def test_p1_kanban_stage_triggers_tracking_langgraph_webhook_chatter_and_scheduler_rls(
    migrated_test_db: str,
) -> None:
    """
    End-to-end P1 Proof under real PostgreSQL 16 FORCE RLS (NOBYPASSRLS):
    1. Kanban stage move logs automatic Field Tracking in Unified Chatter.
    2. Event Automation Rules fire on `contacts.stage_changed`:
       - `run_agent` launches a real LangGraph HITL AgentRun & posts an AI Note into Chatter.
       - `webhook` delivers outbound JSON to an external webhook.
    3. Scheduled Jobs execute due jobs via `FOR UPDATE SKIP LOCKED` per-tenant with zero BYPASSRLS.
    4. Cross-tenant FORCE RLS completely isolates Chatter, Automation Rules/Runs, and Jobs.
    """
    webhook_received: list[dict[str, Any]] = []

    def mock_webhook_handler(req: httpx.Request) -> httpx.Response:
        webhook_received.append({"url": str(req.url), "json": req.read().decode("utf-8")})
        return httpx.Response(200, json={"ok": True})

    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="p1-automation-test-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    app.state.automation_engine._http_transport = httpx.MockTransport(mock_webhook_handler)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        org_a = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "P1 Alpha Org",
                "org_slug": "p1-alpha-org",
                "admin_email": "alpha-p1@example.com",
                "admin_password": "Password#1234",
                "admin_name": "Alpha P1 Admin",
            },
        )
        assert org_a.status_code == 200, org_a.text
        org_a_id = UUID(org_a.json()["org_id"])
        tok_a = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "alpha-p1@example.com", "password": "Password#1234", "org_slug": "p1-alpha-org"},
            )
        ).json()["access_token"]
        headers_a = {"Authorization": f"Bearer {tok_a}"}

        org_b = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "P1 Beta Org",
                "org_slug": "p1-beta-org",
                "admin_email": "beta-p1@example.com",
                "admin_password": "Password#1234",
                "admin_name": "Beta P1 Admin",
            },
        )
        assert org_b.status_code == 200, org_b.text
        tok_b = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "beta-p1@example.com", "password": "Password#1234", "org_slug": "p1-beta-org"},
            )
        ).json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}

        # 1. Create Event Automation Rules (LangGraph Agent + Webhook) in Org A
        r1 = await client.post(
            "/api/v1/automations",
            headers=headers_a,
            json={
                "name": "Auto-Qualify Lead via LangGraph Agent",
                "trigger_event": "contacts.stage_changed",
                "condition": {"to_stage": "qualified"},
                "action_type": "run_agent",
                "action_config": {
                    "graph_name": "lead_qualifier_agent",
                    "prompt_template": "Draft proposal for {full_name}",
                },
            },
        )
        assert r1.status_code == 201

        r2 = await client.post(
            "/api/v1/automations",
            headers=headers_a,
            json={
                "name": "Notify CRM Webhook on Qualification",
                "trigger_event": "contacts.stage_changed",
                "condition": {"to_stage": {"$in": ["qualified", "customer"]}},
                "action_type": "webhook",
                "action_config": {"webhook_url": "https://hooks.example.test/crm"},
            },
        )
        assert r2.status_code == 201

        # 2. Create a contact in `lead` stage and move it via Kanban endpoint to `qualified`
        c_res = await client.post(
            "/api/v1/contacts",
            headers=headers_a,
            json={"full_name": "Eng. Karim Adel", "email": "karim@build.eg", "stage": "lead"},
        )
        assert c_res.status_code == 201
        contact_id = c_res.json()["id"]

        move = await client.post(
            f"/app/contacts/{contact_id}/move-stage",
            headers={**headers_a, "HX-Request": "true"},
            data={"stage": "qualified"},
        )
        assert move.status_code == 200
        assert move.json()["stage"] == "qualified"

        # 3. Verify Unified Chatter has BOTH automatic Field Tracking AND LangGraph AI Note!
        chatter_res = await client.get(f"/api/v1/chatter/contacts_demo.contact/{contact_id}", headers=headers_a)
        assert chatter_res.status_code == 200
        msgs = chatter_res.json()["messages"]
        msg_types = {m["message_type"] for m in msgs}
        assert "tracking" in msg_types
        assert "ai_note" in msg_types
        tracking_msg = next(m for m in msgs if m["message_type"] == "tracking")
        assert tracking_msg["changes"]["stage"] == {"from": "lead", "to": "qualified"}
        ai_msg = next(m for m in msgs if m["message_type"] == "ai_note")
        assert "lead_qualifier_agent" in ai_msg["body"]

        # 4. Verify Automation Execution Runs & Webhook Delivery
        runs_res = await client.get("/api/v1/automations/runs", headers=headers_a)
        assert runs_res.status_code == 200
        runs = runs_res.json()["runs"]
        assert len(runs) == 2
        statuses = {r["status"] for r in runs}
        assert statuses == {"waiting_approval", "succeeded"}
        assert len(webhook_received) == 1
        assert "contacts.stage_changed" in webhook_received[0]["json"]

        # 5. Human comment in Chatter + Contact Form renders Chatter messages
        post_note = await client.post(
            f"/app/chatter/contacts_demo.contact/{contact_id}",
            headers={**headers_a, "HX-Request": "true"},
            data={"body": "تواصلنا مع العميل هاتفياً", "next_url": f"/app/contacts/{contact_id}"},
        )
        assert post_note.status_code == 204
        form_html = await client.get(f"/app/contacts/{contact_id}", headers=headers_a)
        assert form_html.status_code == 200
        assert "تواصلنا مع العميل هاتفياً" in form_html.text
        assert "lead_qualifier_agent" in form_html.text

        # 6. Scheduled Job: create, make due, execute via SKIP LOCKED ticker + Run Now
        job_res = await client.post(
            "/api/v1/jobs",
            headers=headers_a,
            json={
                "name": "Daily AI Sales Digest",
                "schedule_type": "interval",
                "interval_seconds": 60,
                "action_type": "run_agent",
                "action_config": {"graph_name": "daily_digest_agent"},
            },
        )
        assert job_res.status_code == 201
        job_id = UUID(job_res.json()["id"])

        # Backdate next_run_at so SKIP LOCKED ticker picks it up deterministically
        async with tenant_transaction(org_a_id, app.state.session_factory) as session:
            await session.execute(
                update(ScheduledJob)
                .where(ScheduledJob.id == job_id)
                .values(next_run_at=datetime.now(UTC) - timedelta(seconds=30))
            )

        executed = await app.state.scheduler_service.run_due_jobs_once()
        assert executed == 1

        jobs_after = (await client.get("/api/v1/jobs", headers=headers_a)).json()["jobs"]
        assert jobs_after[0]["run_count"] == 1
        assert jobs_after[0]["last_status"] == "waiting_approval"

        run_now = await client.post(f"/api/v1/jobs/{job_id}/run-now", headers=headers_a)
        assert run_now.status_code == 200
        assert run_now.json()["job"]["run_count"] == 2

        # 7. Web UI pages `/app/automations` & `/app/jobs` render cleanly
        auto_page = await client.get("/app/automations", headers=headers_a)
        assert auto_page.status_code == 200
        assert "Auto-Qualify Lead via LangGraph Agent" in auto_page.text

        jobs_page = await client.get("/app/jobs", headers=headers_a)
        assert jobs_page.status_code == 200
        assert "Daily AI Sales Digest" in jobs_page.text

        # 8. Cross-Tenant FORCE RLS Isolation Proof (Org B sees ZERO of Org A's data!)
        assert (await client.get("/api/v1/automations", headers=headers_b)).json()["rules"] == []
        assert (await client.get("/api/v1/automations/runs", headers=headers_b)).json()["runs"] == []
        assert (await client.get("/api/v1/jobs", headers=headers_b)).json()["jobs"] == []
        assert (
            await client.get(f"/api/v1/chatter/contacts_demo.contact/{contact_id}", headers=headers_b)
        ).json()["messages"] == []
