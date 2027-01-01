from __future__ import annotations

import json
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from framework.kernel.context import OrgContext
from framework.runtime.config import get_settings
from framework.runtime.db import tenant_transaction
from framework.security.models import AuditLog
from framework.web.app import create_app


async def _setup_org_admin_and_viewer(
    client: AsyncClient,
) -> tuple[UUID, UUID, dict[str, str], dict[str, str]]:
    slug = f"w2-{uuid4().hex[:6]}"
    admin_email = f"admin-{uuid4().hex[:6]}@demo.local"
    viewer_email = f"viewer-{uuid4().hex[:6]}@demo.local"

    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": "Wave 2 Corp",
            "admin_email": admin_email,
            "admin_name": "Admin W2",
            "admin_password": "Password#2027",
            "default_locale": "ar",
        },
    )
    assert boot.status_code in (200, 201)
    org_id = UUID(boot.json()["org_id"])
    admin_uid = UUID(boot.json()["user_id"])

    login_admin = await client.post(
        "/api/v1/auth/login",
        json={"email": admin_email, "password": "Password#2027", "org_slug": slug},
    )
    admin_hdr = {"Authorization": f"Bearer {login_admin.json()['access_token']}"}

    create_v = await client.post(
        "/api/v1/org/users",
        headers=admin_hdr,
        json={
            "email": viewer_email,
            "full_name": "Viewer W2",
            "password": "Password#2027",
            "role": "viewer",
        },
    )
    assert create_v.status_code in (200, 201)
    login_viewer = await client.post(
        "/api/v1/auth/login",
        json={"email": viewer_email, "password": "Password#2027", "org_slug": slug},
    )
    viewer_hdr = {"Authorization": f"Bearer {login_viewer.json()['access_token']}"}
    return org_id, admin_uid, admin_hdr, viewer_hdr


@pytest.mark.integration
async def test_model_catalog_and_auto_crud_full_lifecycle(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            _org_id, _uid, admin_hdr, _viewer_hdr = await _setup_org_admin_and_viewer(client)

            cat = await client.get("/api/v1/models", headers=admin_hdr)
            assert cat.status_code == 200
            model_names = {m["model_name"] for m in cat.json()["models"]}
            assert {"contacts_demo.contact", "ai_sales.lead"} <= model_names

            c1 = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=admin_hdr,
                json={
                    "values": {
                        "full_name": "م. طارق الحسيني",
                        "email": "tarek@alhosaini.eg",
                        "company": "الحسيني للمقاولات",
                        "stage": "qualified",
                    }
                },
            )
            assert c1.status_code == 201
            cid = c1.json()["id"]
            assert c1.json()["display_name"] == "م. طارق الحسيني"

            dom = json.dumps(["|", ["stage", "=", "qualified"], ["company", "ilike", "الحسيني"]])
            sr = await client.get("/api/v1/models/contacts_demo.contact", headers=admin_hdr, params={"domain": dom})
            assert sr.status_code == 200
            assert sr.json()["count"] == 1
            assert sr.json()["items"][0]["id"] == cid

            ns = await client.get(
                "/api/v1/models/contacts_demo.contact/name-search", headers=admin_hdr, params={"q": "طارق"}
            )
            assert ns.status_code == 200
            assert ns.json()["items"][0]["id"] == cid

            upd = await client.patch(
                f"/api/v1/models/contacts_demo.contact/{cid}",
                headers=admin_hdr,
                json={"values": {"stage": "customer"}},
            )
            assert upd.status_code == 200
            assert upd.json()["stage"] == "customer"

            dup = await client.post(f"/api/v1/models/contacts_demo.contact/{cid}/copy", headers=admin_hdr)
            assert dup.status_code == 201
            assert "(Copy)" in dup.json()["full_name"]
            dup_id = dup.json()["id"]

            rm = await client.delete(f"/api/v1/models/contacts_demo.contact/{dup_id}", headers=admin_hdr)
            assert rm.status_code == 200 and rm.json()["deleted"] is True
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_auto_crud_enforces_rbac_and_readonly_fields(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            _org_id, _uid, admin_hdr, viewer_hdr = await _setup_org_admin_and_viewer(client)

            v_write = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=viewer_hdr,
                json={"values": {"full_name": "Blocked", "email": "b@b.com"}},
            )
            assert v_write.status_code == 403

            lead_create = await client.post(
                "/api/v1/models/ai_sales.lead",
                headers=admin_hdr,
                json={"values": {"company_name": "شركة النور", "domain": "alnoor.eg", "sector": "construction", "country": "EG"}},
            )
            assert lead_create.status_code == 201
            lid = lead_create.json()["id"]

            ro_attempt = await client.patch(
                f"/api/v1/models/ai_sales.lead/{lid}",
                headers=admin_hdr,
                json={"values": {"suppressed": True}},
            )
            assert ro_attempt.status_code == 403
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_auto_mcp_respects_caller_permissions_and_hitl(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            _org_id, _uid, admin_hdr, viewer_hdr = await _setup_org_admin_and_viewer(client)

            await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=admin_hdr,
                json={"values": {"full_name": "Customer One", "email": "c1@test.eg", "stage": "customer"}},
            )

            mcp_search = await client.post(
                "/api/v1/ai/mcp/invoke",
                headers=admin_hdr,
                json={"tool_name": "search_contacts_demo_contact", "arguments": {"domain": [["stage", "=", "customer"]]}},
            )
            assert mcp_search.status_code == 200
            assert mcp_search.json()["result"]["count"] == 1

            mcp_hitl = await client.post(
                "/api/v1/ai/mcp/invoke",
                headers=admin_hdr,
                json={
                    "tool_name": "create_ai_sales_lead",
                    "arguments": {"values": {"company_name": "شركة الصفوة", "sector": "construction", "country": "SA"}},
                },
            )
            assert mcp_hitl.status_code == 200
            assert mcp_hitl.json()["result"]["status"] == "awaiting_approval"

            mcp_viewer_blocked = await client.post(
                "/api/v1/ai/mcp/invoke",
                headers=viewer_hdr,
                json={"tool_name": "create_ai_sales_lead", "arguments": {"values": {"company_name": "Hack"}}},
            )
            assert mcp_viewer_blocked.status_code == 403
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_audited_sudo_writes_explicit_audit_log_entry(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            org_id, admin_uid, _admin_hdr, _viewer_hdr = await _setup_org_admin_and_viewer(client)

        spec = app.state.model_registry.get("contacts_demo.contact")
        assert spec is not None
        member_ctx = OrgContext(
            user_id=admin_uid,
            org_id=org_id,
            role="member",
            permissions=frozenset({"contacts:read"}),
        )
        sudo_rec = await spec.service.create(
            member_ctx.sudo("Automated ERP partner import"),
            {"full_name": "Sudo Audited Contact", "email": "sudo@audited.eg"},
        )
        assert sudo_rec["id"]

        async with tenant_transaction(org_id, app.state.session_factory) as session:
            audit_row = (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == "sudo.create", AuditLog.resource_id == sudo_rec["id"])
                )
            ).scalar_one_or_none()
            assert audit_row is not None
            assert audit_row.metadata_json.get("sudo_reason") == "Automated ERP partner import"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
