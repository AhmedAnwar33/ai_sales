from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from framework.runtime.config import get_settings
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME


async def _login_web_and_api(client: AsyncClient) -> tuple[dict[str, str], str]:
    slug = f"w3-{uuid4().hex[:6]}"
    email = f"u3-{uuid4().hex[:6]}@demo.local"
    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": "Wave 3 Corp",
            "admin_email": email,
            "admin_name": "Original Name",
            "admin_password": "Password#2027",
            "default_locale": "ar",
        },
    )
    assert boot.status_code in (200, 201)

    login_tok = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "Password#2027", "org_slug": slug},
    )
    hdr = {"Authorization": f"Bearer {login_tok.json()['access_token']}"}

    await client.get("/auth/login")
    csrf = client.cookies.get(CSRF_COOKIE_NAME, "")
    wlogin = await client.post(
        "/auth/login",
        data={"email": email, "password": "Password#2027", "org_slug": slug, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert wlogin.status_code == 303
    return hdr, csrf


@pytest.mark.integration
async def test_workspace_profile_update_apps_and_settings_pages(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            _hdr, csrf = await _login_web_and_api(client)

            prof_get = await client.get("/app/profile")
            assert prof_get.status_code == 200
            assert "Original Name" in prof_get.text

            prof_save = await client.post(
                "/app/profile",
                data={
                    "full_name": "Updated Wave3 User",
                    "phone": "+201001112223",
                    "locale": "ar",
                    "timezone": "Africa/Cairo",
                    "csrf_token": csrf,
                },
                follow_redirects=False,
            )
            assert prof_save.status_code == 303
            prof_after = await client.get("/app/profile")
            assert "Updated Wave3 User" in prof_after.text

            apps_page = await client.get("/app/apps")
            assert apps_page.status_code == 200
            assert "ai_sales" in apps_page.text and "contacts_demo" in apps_page.text

            settings_page = await client.get("/app/settings")
            assert settings_page.status_code == 200
            assert "ai_first_platform_test" in settings_page.text
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_command_palette_returns_commands_and_searchable_models(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            hdr, _csrf = await _login_web_and_api(client)
            cmds = await client.get("/api/v1/workspace/commands", headers=hdr)
            assert cmds.status_code == 200
            urls = {c["url"] for c in cmds.json()["commands"]}
            assert {"/app/profile", "/app/apps", "/app/settings", "/web/database/manager"} <= urls
            assert "contacts_demo.contact" in cmds.json()["searchable_models"]
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_contacts_list_sorting_and_csv_export_controls(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            hdr, _csrf = await _login_web_and_api(client)
            c_b = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=hdr,
                json={"values": {"full_name": "Zaid Builders", "email": "zaid@builders.eg", "stage": "qualified"}},
            )
            c_a = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=hdr,
                json={"values": {"full_name": "Amina Contracting", "email": "amina@contract.eg", "stage": "lead"}},
            )
            assert c_a.status_code == 201 and c_b.status_code == 201

            sorted_list = await client.get("/app/contacts?view=list&sort=full_name:asc")
            assert sorted_list.status_code == 200
            assert sorted_list.text.index("Amina Contracting") < sorted_list.text.index("Zaid Builders")
            assert "exportSelectedCsv" in sorted_list.text
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_record_aware_ai_copilot_detects_open_record(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            hdr, _csrf = await _login_web_and_api(client)
            c_a = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=hdr,
                json={"values": {"full_name": "Amina Contracting", "email": "amina@contract.eg", "stage": "lead"}},
            )
            assert c_a.status_code == 201

            cop = await client.post(
                "/api/v1/ai/copilot/ask",
                headers=hdr,
                json={
                    "question": "لخّص حالة العميل واقترح الخطوة القادمة",
                    "model_name": "contacts_demo.contact",
                    "record_id": c_a.json()["id"],
                },
            )
            assert cop.status_code == 200
            data = cop.json()
            assert data["record_detected"] is True
            assert data["record_summary"]["display_name"] == "Amina Contracting"
            assert "Amina Contracting" in data["answer"]
            assert "search_contacts_demo_contact" in data["allowed_mcp_tools"]
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
