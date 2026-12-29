from __future__ import annotations

import httpx
import pytest

from framework.kernel.manifest import ActionDefinition, ActionRegistry
from framework.kernel.menus import MenuItem, MenuRegistry
from framework.runtime.config import Settings
from framework.runtime.sequences import format_sequence_value
from framework.web.app import create_app


@pytest.mark.unit
def test_menu_registry_hierarchy_and_sequence_formatting() -> None:
    actions = ActionRegistry(prefix="/app")
    actions.register(
        ActionDefinition(id="crm.leads", module="crm", path="leads", model="crm.lead", title_key="crm.leads")
    )
    actions.register(
        ActionDefinition(id="extra.sync", module="extra", path="sync", model="extra.sync", title_key="extra.sync")
    )
    menus = MenuRegistry()
    menus.register(MenuItem("crm", "المبيعات", "Sales", icon="ti-briefcase", sequence=10))
    menus.register(MenuItem("crm.leads", "الفرص", "Leads", icon="ti-star", action_id="crm.leads", parent_id="crm", sequence=1))

    tree = menus.build_tree(actions)
    assert tree[0]["id"] == "crm"
    assert tree[0]["children"][0]["url"] == "/app/leads"
    # Unattached action auto-placed into Apps & Modules group
    apps = next(g for g in tree if g["id"] == "apps")
    assert apps["children"][0]["url"] == "/app/sync"

    assert format_sequence_value(prefix="CNT/", suffix="", number=7, padding=4, use_year=True, year=2026) == "CNT/2026/0007"
    assert format_sequence_value(prefix="INV-", suffix="-EG", number=42, padding=5, use_year=False) == "INV-00042-EG"


@pytest.mark.integration
async def test_p2_sequences_weasyprint_pdf_email_record_scope_group_by_favorites_and_menus(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="p2-suite-integration-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Bootstrap Org A & Org B
        org_a = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "P2 Nile Corp",
                "org_slug": "p2-nile",
                "admin_email": "admin-p2@nile.eg",
                "admin_password": "Password#1234",
                "admin_name": "Nile Admin",
            },
        )
        assert org_a.status_code == 200
        tok_admin = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "admin-p2@nile.eg", "password": "Password#1234", "org_slug": "p2-nile"},
            )
        ).json()["access_token"]
        headers_admin = {"Authorization": f"Bearer {tok_admin}"}

        org_b = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "P2 Delta Corp",
                "org_slug": "p2-delta",
                "admin_email": "admin-p2@delta.eg",
                "admin_password": "Password#1234",
                "admin_name": "Delta Admin",
            },
        )
        assert org_b.status_code == 200
        tok_b = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "admin-p2@delta.eg", "password": "Password#1234", "org_slug": "p2-delta"},
            )
        ).json()["access_token"]
        headers_b = {"Authorization": f"Bearer {tok_b}"}

        # 2. Create two Sales Reps (role='member') in Org A to verify Record-Level Scope
        rep1 = (
            await client.post(
                "/api/v1/org/users",
                headers=headers_admin,
                json={"email": "rep1@nile.eg", "password": "Password#1234", "full_name": "Rep One", "role": "member"},
            )
        ).json()
        rep2 = (
            await client.post(
                "/api/v1/org/users",
                headers=headers_admin,
                json={"email": "rep2@nile.eg", "password": "Password#1234", "full_name": "Rep Two", "role": "member"},
            )
        ).json()
        tok_rep1 = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "rep1@nile.eg", "password": "Password#1234", "org_slug": "p2-nile"},
            )
        ).json()["access_token"]
        headers_rep1 = {"Authorization": f"Bearer {tok_rep1}"}

        # 3. Smart Atomic Sequences per tenant (CNT/YYYY/0001, 0002 in Org A; independent 0001 in Org B)
        c1 = (
            await client.post(
                "/api/v1/contacts",
                headers=headers_admin,
                json={
                    "full_name": "Client Alpha",
                    "email": "c1@client.eg",
                    "company": "Alpha Build",
                    "stage": "qualified",
                    "owner_id": rep1["user_id"],
                },
            )
        ).json()
        c2 = (
            await client.post(
                "/api/v1/contacts",
                headers=headers_admin,
                json={
                    "full_name": "Client Beta",
                    "email": "c2@client.eg",
                    "company": "Beta Build",
                    "stage": "lead",
                    "owner_id": rep2["user_id"],
                },
            )
        ).json()
        cb1 = (
            await client.post(
                "/api/v1/contacts",
                headers=headers_b,
                json={"full_name": "Delta Client", "email": "d1@delta.eg"},
            )
        ).json()
        assert c1["code"].endswith("/0001") and c1["code"].startswith("CNT/")
        assert c2["code"].endswith("/0002") and c2["code"].startswith("CNT/")
        assert cb1["code"].endswith("/0001")  # Org B has its own isolated counter!

        # 4. Record-Level Scope: Admin sees both; Rep 1 sees ONLY Client Alpha (not Rep 2's Client Beta!)
        admin_contacts = (await client.get("/api/v1/contacts", headers=headers_admin)).json()["contacts"]
        assert {c["full_name"] for c in admin_contacts} == {"Client Alpha", "Client Beta"}

        rep1_contacts = (await client.get("/api/v1/contacts", headers=headers_rep1)).json()["contacts"]
        assert [c["full_name"] for c in rep1_contacts] == ["Client Alpha"]

        # 5. Real WeasyPrint RTL PDF Export + HTML Email Template Renderer
        pdf_res = await client.get(f"/app/contacts/{c1['id']}/pdf", headers=headers_admin)
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"] == "application/pdf"
        assert pdf_res.content.startswith(b"%PDF-1.")
        assert len(pdf_res.content) > 1500

        email_res = await client.post(
            "/api/v1/documents/render-email",
            headers=headers_admin,
            json={
                "subject": "عرض سعر مبدئي",
                "recipient_name": "م. طارق",
                "message_body": "نرحب بتعاونكم معنا.",
                "reference_code": c1["code"],
                "locale": "ar",
            },
        )
        assert email_res.status_code == 200
        assert c1["code"] in email_res.json()["html"]
        assert "م. طارق" in email_res.json()["html"]

        # 6. Search Engine: Group By + Saved Favorite Filter + Hierarchical Sidebar Menus
        fav_res = await client.post(
            "/app/saved-filters",
            headers={**headers_admin, "HX-Request": "true"},
            data={
                "action_id": "contacts_demo.contacts",
                "name": "المؤهلون حسب المرحلة",
                "stage": "qualified",
                "group_by": "stage",
                "is_shared": "true",
                "next_url": "/app/contacts?view=list&stage=qualified&group_by=stage",
            },
        )
        assert fav_res.status_code == 204

        grouped_page = await client.get(
            "/app/contacts?view=list&group_by=stage",
            headers=headers_admin,
        )
        assert grouped_page.status_code == 200
        assert "o-group-section" in grouped_page.text
        assert "المؤهلون حسب المرحلة" in grouped_page.text
        assert "المبيعات والعملاء" in grouped_page.text
        assert "الذكاء والأتمتة" in grouped_page.text

        # Org B does NOT see Org A's saved favorite (FORCE RLS!)
        org_b_page = await client.get("/app/contacts?view=list", headers=headers_b)
        assert org_b_page.status_code == 200
        assert "المؤهلون حسب المرحلة" not in org_b_page.text
