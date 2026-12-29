from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from framework.ai.models import AgentRun, RagChunk
from framework.runtime.config import Settings
from framework.runtime.db import make_async_engine, make_session_factory, unscoped_transaction
from framework.web.app import create_app


@pytest.mark.integration
async def test_phase4_restart_resilient_hitl_rls_rag_acl_and_mcp(migrated_test_db: str) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="phase4-integration-secret-0123456789-abcdef",
        _env_file=None,
    )

    # --- Process Instance #1 ---
    app_v1 = create_app(cfg)
    transport_v1 = httpx.ASGITransport(app=app_v1)

    async with httpx.AsyncClient(transport=transport_v1, base_url="http://test") as client:
        # 1. Bootstrap Org A & Org B
        res_a = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_slug": "ai-org-a",
                "org_name": "AI Org A",
                "admin_email": "admin@aia.eg",
                "admin_name": "AI Admin A",
                "admin_password": "Password#1234",
            },
        )
        assert res_a.status_code == 200, res_a.text

        res_b = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_slug": "ai-org-b",
                "org_name": "AI Org B",
                "admin_email": "admin@aib.sa",
                "admin_name": "AI Admin B",
                "admin_password": "Password#5678",
            },
        )
        assert res_b.status_code == 200, res_b.text

        login_admin_a = await client.post(
            "/api/v1/auth/login",
            json={"email": "admin@aia.eg", "password": "Password#1234", "org_slug": "ai-org-a"},
        )
        headers_admin_a = {"Authorization": f"Bearer {login_admin_a.json()['access_token']}"}

        login_admin_b = await client.post(
            "/api/v1/auth/login",
            json={"email": "admin@aib.sa", "password": "Password#5678", "org_slug": "ai-org-b"},
        )
        headers_admin_b = {"Authorization": f"Bearer {login_admin_b.json()['access_token']}"}

        # Create a `member` user in Org A (has agents:run, lacks hitl:approve & admin-only RAG ACL)
        create_member = await client.post(
            "/api/v1/org/users",
            headers=headers_admin_a,
            json={
                "email": "member@aia.eg",
                "full_name": "AI Member A",
                "password": "MemberPass#123",
                "role": "member",
            },
        )
        assert create_member.status_code == 200, create_member.text

        login_member_a = await client.post(
            "/api/v1/auth/login",
            json={"email": "member@aia.eg", "password": "MemberPass#123", "org_slug": "ai-org-a"},
        )
        headers_member_a = {"Authorization": f"Bearer {login_member_a.json()['access_token']}"}

        # 2. Start durable HITL agent runs (pure interrupt() pauses & saves checkpoint to PostgreSQL)
        start_approve = await client.post(
            "/api/v1/ai/runs",
            headers=headers_member_a,
            json={
                "graph_name": "hitl_approval",
                "payload": {"action_name": "send_enterprise_quote", "amount_egp": 250000},
            },
        )
        assert start_approve.status_code == 201, start_approve.text
        run1 = start_approve.json()
        thread_id_1 = run1["thread_id"]
        assert run1["status"] == "awaiting_approval"
        assert run1["pending_approval"]["action_name"] == "send_enterprise_quote"

        start_reject = await client.post(
            "/api/v1/ai/runs",
            headers=headers_member_a,
            json={
                "graph_name": "hitl_approval",
                "payload": {"action_name": "bulk_delete_leads", "count": 500},
            },
        )
        assert start_reject.status_code == 201, start_reject.text
        thread_id_2 = start_reject.json()["thread_id"]

        # 3. RBAC Check: member CANNOT approve HITL (403)
        member_resume = await client.post(
            f"/api/v1/ai/runs/{thread_id_1}/resume",
            headers=headers_member_a,
            json={"approved": True, "reason": "self-approve attempt"},
        )
        assert member_resume.status_code == 403

        # 4. Cross-Tenant thread_id Isolation Proof (Org B MUST get 404 on get & resume!)
        assert (await client.get(f"/api/v1/ai/runs/{thread_id_1}", headers=headers_admin_b)).status_code == 404
        assert (
            await client.post(
                f"/api/v1/ai/runs/{thread_id_1}/resume",
                headers=headers_admin_b,
                json={"approved": True, "reason": "cross-tenant hijack"},
            )
        ).status_code == 404

        # 5. Hybrid RAG Ingestion with Pre-Retrieval Role ACL
        doc_secret = await client.post(
            "/api/v1/ai/rag/documents",
            headers=headers_admin_a,
            json={
                "title": "Executive Compensation Policy",
                "content": "Confidential executive bonus formula and board salary bands for 2026.",
                "allowed_roles": ["tenant_admin"],
            },
        )
        assert doc_secret.status_code == 201, doc_secret.text

        doc_public = await client.post(
            "/api/v1/ai/rag/documents",
            headers=headers_admin_a,
            json={
                "title": "Public Onboarding Handbook",
                "content": "Company policy handbook for engineering onboarding and workspace setup 2026.",
                "allowed_roles": [],
            },
        )
        assert doc_public.status_code == 201, doc_public.text

        # Pre-Retrieval ACL Proof: member sees ONLY Public Onboarding Handbook (NEVER executive doc!)
        member_search = await client.post(
            "/api/v1/ai/rag/search",
            headers=headers_member_a,
            json={"query": "policy executive bonus handbook 2026", "limit": 5},
        )
        assert member_search.status_code == 200, member_search.text
        member_titles = [r["title"] for r in member_search.json()["results"]]
        assert "Public Onboarding Handbook" in member_titles
        assert "Executive Compensation Policy" not in member_titles

        # Admin in Org A sees BOTH documents with real RRF + cosine scores
        admin_search = await client.post(
            "/api/v1/ai/rag/search",
            headers=headers_admin_a,
            json={"query": "policy executive bonus handbook 2026", "limit": 5},
        )
        assert admin_search.status_code == 200
        admin_titles = [r["title"] for r in admin_search.json()["results"]]
        assert "Executive Compensation Policy" in admin_titles
        assert "Public Onboarding Handbook" in admin_titles
        assert admin_search.json()["results"][0]["rrf_score"] > 0

        # Org B admin sees ZERO chunks (FORCE RLS cross-tenant proof!)
        org_b_search = await client.post(
            "/api/v1/ai/rag/search",
            headers=headers_admin_b,
            json={"query": "policy executive bonus handbook 2026", "limit": 5},
        )
        assert org_b_search.status_code == 200
        assert org_b_search.json()["results"] == []

        # 6. FastMCP Tools Metadata
        mcp_res = await client.get("/api/v1/ai/mcp/tools", headers=headers_admin_a)
        assert mcp_res.status_code == 200
        tools_by_name = {t["name"]: t["safety_class"] for t in mcp_res.json()["tools"]}
        assert tools_by_name["search_knowledge_base"] == "READ_ONLY"
        assert tools_by_name["request_sensitive_action"] == "WRITE_REQUIRES_APPROVAL"

    # Simulate FULL process restart: dispose app_v1 completely!
    await app_v1.state.engine.dispose()
    await app_v1.state.admin_engine.dispose()

    # --- Process Instance #2 (Fresh App, Zero In-Memory State!) ---
    app_v2 = create_app(cfg)
    transport_v2 = httpx.ASGITransport(app=app_v2)
    try:
        async with httpx.AsyncClient(transport=transport_v2, base_url="http://test") as client2:
            # Verify /app/approvals UI shows the persisted awaiting_approval runs
            approvals_ui = await client2.get("/app/approvals", headers=headers_admin_a)
            assert approvals_ui.status_code == 200
            assert "موافقات الوكلاء" in approvals_ui.text
            assert thread_id_1 in approvals_ui.text

            # Resume run #1 AFTER full restart -> MUST complete from PostgreSQL checkpoint!
            resumed_ok = await client2.post(
                f"/api/v1/ai/runs/{thread_id_1}/resume",
                headers=headers_admin_a,
                json={"approved": True, "reason": "Approved by CFO"},
            )
            assert resumed_ok.status_code == 200, resumed_ok.text
            data1 = resumed_ok.json()
            assert data1["status"] == "completed"
            assert data1["pending_approval"] is None
            assert data1["output"]["executed"] is True
            assert data1["output"]["decision"]["reason"] == "Approved by CFO"

            # Resume run #2 with rejection -> MUST route to rejected without executing!
            resumed_rej = await client2.post(
                f"/api/v1/ai/runs/{thread_id_2}/resume",
                headers=headers_admin_a,
                json={"approved": False, "reason": "Too risky"},
            )
            assert resumed_rej.status_code == 200, resumed_rej.text
            data2 = resumed_rej.json()
            assert data2["status"] == "rejected"
            assert data2["output"]["executed"] is False
            assert data2["output"]["reason"] == "Too risky"

            # Direct DB check: unscoped transaction sees 0 rows in agent_runs & rag_chunks (FORCE RLS)
            engine = make_async_engine(migrated_test_db, cfg=cfg)
            sf = make_session_factory(engine)
            try:
                async with unscoped_transaction(sf) as session:
                    assert (await session.execute(select(AgentRun))).scalars().all() == []
                    assert (await session.execute(select(RagChunk))).scalars().all() == []
            finally:
                await engine.dispose()
    finally:
        await app_v2.state.engine.dispose()
        await app_v2.state.admin_engine.dispose()
