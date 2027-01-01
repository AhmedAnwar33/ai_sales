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


@pytest.mark.integration
async def test_wave2_auto_crud_domain_rbac_auto_mcp_and_audited_sudo(
    migrated_test_db: str,
) -> None:
    assert migrated_test_db
    cfg = get_settings()
    app = create_app(cfg)
    transport = ASGITransport(app=app)

    slug = f"w2-{uuid4().hex[:6]}"
    admin_email = f"admin-{uuid4().hex[:6]}@demo.local"
    viewer_email = f"viewer-{uuid4().hex[:6]}@demo.local"

    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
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

        login_admin = await client.post(
            "/api/v1/auth/login",
            json={"email": admin_email, "password": "Password#2027", "org_slug": slug},
        )
        admin_hdr = {"Authorization": f"Bearer {login_admin.json()['access_token']}"}

        # Create a viewer user to test strict user-scoped RBAC on Auto-CRUD and Auto-MCP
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

        # 1) Model catalog exposes contacts_demo.contact & ai_sales.lead
        cat = await client.get("/api/v1/models", headers=admin_hdr)
        assert cat.status_code == 200
        model_names = {m["model_name"] for m in cat.json()["models"]}
        assert {"contacts_demo.contact", "ai_sales.lead"} <= model_names

        # 2) Auto-CRUD create -> domain search -> name-search -> write -> copy -> unlink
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

        # Viewer MUST get 403 on Auto-CRUD write
        v_write = await client.post(
            "/api/v1/models/contacts_demo.contact",
            headers=viewer_hdr,
            json={"values": {"full_name": "Blocked", "email": "b@b.com"}},
        )
        assert v_write.status_code == 403

        # Server-side readonly field enforcement on ai_sales.lead (`suppressed` is readonly)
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

        # 3) Auto-MCP: executes strictly under caller permissions (admin allowed, viewer blocked, HITL gated)
        mcp_search = await client.post(
            "/api/v1/ai/mcp/invoke",
            headers=admin_hdr,
            json={"tool_name": "search_contacts_demo_contact", "arguments": {"domain": [["stage", "=", "customer"]]}},
        )
        assert mcp_search.status_code == 200
        assert mcp_search.json()["result"]["count"] == 2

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

        # Viewer invoking write MCP tool MUST be blocked with 403 (Agent never exceeds user privileges!)
        mcp_viewer_blocked = await client.post(
            "/api/v1/ai/mcp/invoke",
            headers=viewer_hdr,
            json={"tool_name": "create_ai_sales_lead", "arguments": {"values": {"company_name": "Hack"}}},
        )
        assert mcp_viewer_blocked.status_code == 403

        # Cleanup copy via DELETE
        rm = await client.delete(f"/api/v1/models/contacts_demo.contact/{dup_id}", headers=admin_hdr)
        assert rm.status_code == 200 and rm.json()["deleted"] is True

    # 4) Audited sudo() writes explicit AuditLog entry
    spec = app.state.model_registry.get("contacts_demo.contact")
    assert spec is not None
    member_ctx = OrgContext(
        user_id=UUID(boot.json()["user_id"]),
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
