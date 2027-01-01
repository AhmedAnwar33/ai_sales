from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from framework.ai.models import AgentRun, RagChunk
from framework.runtime.config import Settings
from framework.runtime.db import make_async_engine, make_session_factory, unscoped_transaction
from framework.web.app import create_app


def _make_cfg(migrated_test_db: str) -> Settings:
    return Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="phase4-integration-secret-0123456789-abcdef",
        _env_file=None,  # type: ignore[call-arg]
    )


async def _setup_org_with_member(
    client: httpx.AsyncClient,
    *,
    prefix: str,
) -> tuple[dict[str, str], dict[str, str]]:
    tag = uuid4().hex[:6]
    slug = f"{prefix}-{tag}"
    admin_email = f"admin-{tag}@{prefix}.local"
    member_email = f"member-{tag}@{prefix}.local"

    res = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"Org {slug}",
            "admin_email": admin_email,
            "admin_name": "AI Admin",
            "admin_password": "Password#1234",
        },
    )
    assert res.status_code == 200, res.text
    login_a = await client.post(
        "/api/v1/auth/login",
        json={"email": admin_email, "password": "Password#1234", "org_slug": slug},
    )
    admin_hdr = {"Authorization": f"Bearer {login_a.json()['access_token']}"}

    create_m = await client.post(
        "/api/v1/org/users",
        headers=admin_hdr,
        json={
            "email": member_email,
            "full_name": "AI Member",
            "password": "MemberPass#123",
            "role": "member",
        },
    )
    assert create_m.status_code == 200, create_m.text
    login_m = await client.post(
        "/api/v1/auth/login",
        json={"email": member_email, "password": "MemberPass#123", "org_slug": slug},
    )
    member_hdr = {"Authorization": f"Bearer {login_m.json()['access_token']}"}
    return admin_hdr, member_hdr


@pytest.mark.integration
async def test_hitl_restart_resilience_approve_and_reject(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    app_v1 = create_app(cfg)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_v1), base_url="http://test") as client:
            headers_admin, headers_member = await _setup_org_with_member(client, prefix="hitl-res")

            start_approve = await client.post(
                "/api/v1/ai/runs",
                headers=headers_member,
                json={"graph_name": "hitl_approval", "payload": {"action_name": "send_enterprise_quote", "amount_egp": 250000}},
            )
            assert start_approve.status_code == 201, start_approve.text
            run1 = start_approve.json()
            thread_id_1 = run1["thread_id"]
            assert run1["status"] == "awaiting_approval"
            assert run1["pending_approval"]["action_name"] == "send_enterprise_quote"

            start_reject = await client.post(
                "/api/v1/ai/runs",
                headers=headers_member,
                json={"graph_name": "hitl_approval", "payload": {"action_name": "bulk_delete_leads", "count": 500}},
            )
            assert start_reject.status_code == 201
            thread_id_2 = start_reject.json()["thread_id"]
    finally:
        await app_v1.state.engine.dispose()
        await app_v1.state.admin_engine.dispose()

    app_v2 = create_app(cfg)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_v2), base_url="http://test") as client2:
            approvals_ui = await client2.get("/app/approvals", headers=headers_admin)
            assert approvals_ui.status_code == 200
            assert "موافقات الوكلاء" in approvals_ui.text
            assert thread_id_1 in approvals_ui.text

            resumed_ok = await client2.post(
                f"/api/v1/ai/runs/{thread_id_1}/resume",
                headers=headers_admin,
                json={"approved": True, "reason": "Approved by CFO"},
            )
            assert resumed_ok.status_code == 200, resumed_ok.text
            data1 = resumed_ok.json()
            assert data1["status"] == "completed"
            assert data1["pending_approval"] is None
            assert data1["output"]["executed"] is True
            assert data1["output"]["decision"]["reason"] == "Approved by CFO"

            resumed_rej = await client2.post(
                f"/api/v1/ai/runs/{thread_id_2}/resume",
                headers=headers_admin,
                json={"approved": False, "reason": "Too risky"},
            )
            assert resumed_rej.status_code == 200, resumed_rej.text
            data2 = resumed_rej.json()
            assert data2["status"] == "rejected"
            assert data2["output"]["executed"] is False
            assert data2["output"]["reason"] == "Too risky"
    finally:
        await app_v2.state.engine.dispose()
        await app_v2.state.admin_engine.dispose()


@pytest.mark.integration
async def test_hitl_rbac_and_cross_tenant_thread_isolation(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    app = create_app(cfg)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            _admin_a, member_a = await _setup_org_with_member(client, prefix="hitl-iso-a")
            admin_b, _member_b = await _setup_org_with_member(client, prefix="hitl-iso-b")

            start = await client.post(
                "/api/v1/ai/runs",
                headers=member_a,
                json={"graph_name": "hitl_approval", "payload": {"action_name": "send_quote"}},
            )
            assert start.status_code == 201
            tid = start.json()["thread_id"]

            assert (
                await client.post(
                    f"/api/v1/ai/runs/{tid}/resume",
                    headers=member_a,
                    json={"approved": True, "reason": "self-approve"},
                )
            ).status_code == 403

            assert (await client.get(f"/api/v1/ai/runs/{tid}", headers=admin_b)).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/ai/runs/{tid}/resume",
                    headers=admin_b,
                    json={"approved": True, "reason": "cross-tenant hijack"},
                )
            ).status_code == 404
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_hybrid_rag_pre_retrieval_role_acl_and_rls_isolation(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    app = create_app(cfg)
    engine = make_async_engine(migrated_test_db, cfg=cfg)
    sf = make_session_factory(engine)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            admin_a, member_a = await _setup_org_with_member(client, prefix="rag-a")
            admin_b, _member_b = await _setup_org_with_member(client, prefix="rag-b")

            doc_secret = await client.post(
                "/api/v1/ai/rag/documents",
                headers=admin_a,
                json={
                    "title": "Executive Compensation Policy",
                    "content": "Confidential executive bonus formula and board salary bands for 2026.",
                    "allowed_roles": ["tenant_admin"],
                },
            )
            assert doc_secret.status_code == 201

            doc_public = await client.post(
                "/api/v1/ai/rag/documents",
                headers=admin_a,
                json={
                    "title": "Public Onboarding Handbook",
                    "content": "Company policy handbook for engineering onboarding and workspace setup 2026.",
                    "allowed_roles": [],
                },
            )
            assert doc_public.status_code == 201

            member_search = await client.post(
                "/api/v1/ai/rag/search",
                headers=member_a,
                json={"query": "policy executive bonus handbook 2026", "limit": 5},
            )
            assert member_search.status_code == 200
            member_titles = [r["title"] for r in member_search.json()["results"]]
            assert "Public Onboarding Handbook" in member_titles
            assert "Executive Compensation Policy" not in member_titles

            admin_search = await client.post(
                "/api/v1/ai/rag/search",
                headers=admin_a,
                json={"query": "policy executive bonus handbook 2026", "limit": 5},
            )
            assert admin_search.status_code == 200
            admin_titles = [r["title"] for r in admin_search.json()["results"]]
            assert "Executive Compensation Policy" in admin_titles
            assert "Public Onboarding Handbook" in admin_titles
            assert admin_search.json()["results"][0]["rrf_score"] > 0

            org_b_search = await client.post(
                "/api/v1/ai/rag/search",
                headers=admin_b,
                json={"query": "policy executive bonus handbook 2026", "limit": 5},
            )
            assert org_b_search.status_code == 200
            assert org_b_search.json()["results"] == []

            async with unscoped_transaction(sf) as session:
                assert (await session.execute(select(AgentRun))).scalars().all() == []
                assert (await session.execute(select(RagChunk))).scalars().all() == []
    finally:
        await engine.dispose()
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_fastmcp_tools_metadata_safety_classes(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            admin_a, _member_a = await _setup_org_with_member(client, prefix="mcp-meta")
            mcp_res = await client.get("/api/v1/ai/mcp/tools", headers=admin_a)
            assert mcp_res.status_code == 200
            tools_by_name = {t["name"]: t["safety_class"] for t in mcp_res.json()["tools"]}
            assert tools_by_name["search_knowledge_base"] == "READ_ONLY"
            assert tools_by_name["request_sensitive_action"] == "WRITE_REQUIRES_APPROVAL"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
