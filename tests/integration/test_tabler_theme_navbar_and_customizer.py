from __future__ import annotations

from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from framework.web.app import create_app


async def _bootstrap_user(client: AsyncClient, prefix: str) -> tuple[dict[str, str], str]:
    slug = f"{prefix}-{uuid4().hex[:6]}"
    email = f"theme-{slug}@test.local"
    pw = "StrongPass#2026"
    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"Org {slug}",
            "admin_email": email,
            "admin_name": "Theme User",
            "admin_password": pw,
        },
    )
    assert boot.status_code == 200, boot.text
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": pw, "org_slug": slug})
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}, token


@pytest.mark.integration
async def test_tabler_theme_defaults_and_ssr_active_nav_guard(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app()
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver") as client:
            hdr_a, tok_a = await _bootstrap_user(client, "theme-def")

            get_a = await client.get("/api/v1/workspace/theme-prefs", headers=hdr_a)
            assert get_a.status_code == 200, get_a.text
            prefs_a = get_a.json()["preferences"]
            assert prefs_a["navLayout"] == "navbar"
            assert prefs_a["navbarBehavior"] == "sticky"
            assert prefs_a["containerWidth"] == "default"
            assert prefs_a["navStyle"] == "attached"
            assert prefs_a["offcanvasStyle"] == "attached"
            assert prefs_a["fontSize"] == "medium"

            page_default = await client.get("/app", cookies={"aifw_access_token": tok_a})
            assert page_default.status_code == 200
            assert 'data-nav-layout="navbar"' in page_default.text
            assert 'data-theme-font-size="medium"' in page_default.text
            assert 'data-navbar-behavior="sticky"' in page_default.text
            assert 'data-pref-key="containerWidth"' in page_default.text
            assert 'data-pref-key="fontSize"' in page_default.text
            assert 'data-pref-key="navStyle"' in page_default.text
            assert 'data-pref-key="offcanvasStyle"' in page_default.text
            assert "data-save-theme" in page_default.text
            assert "app-footer" in page_default.text
            # Automatic content-hashed static asset URLs (no manual ?v=1.8.2)
            assert "/static/css/platform.css?v=" in page_default.text
            assert "?v=1.8.2" not in page_default.text

            nav_html_default = page_default.text.split('<nav id="app-nav"', 1)[1].split("</nav>", 1)[0]
            assert nav_html_default.count('aria-current="page"') == 1

            page_cockpit = await client.get("/app/ai-sales-dashboard", cookies={"aifw_access_token": tok_a})
            assert page_cockpit.status_code == 200
            nav_html_cockpit = page_cockpit.text.split('<nav id="app-nav"', 1)[1].split("</nav>", 1)[0]
            assert nav_html_cockpit.count('aria-current="page"') == 1
            assert "is-group-active" in nav_html_cockpit
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_tabler_theme_server_persistence_and_zero_fouc_ssr(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app()
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver") as client:
            hdr_a, tok_a = await _bootstrap_user(client, "theme-save")

            custom_payload = {
                "colorMode": "dark",
                "primaryColor": "odoo",
                "themeBase": "zinc",
                "radiusMode": "soft",
                "fontFamily": "system",
                "fontSize": "small",
                "sidebarMode": "dark",
                "navLayout": "sidebar",
                "containerWidth": "boxed",
                "navbarBehavior": "default",
                "navStyle": "floating",
                "offcanvasStyle": "floating",
            }
            put_a = await client.put("/api/v1/workspace/theme-prefs", headers=hdr_a, json=custom_payload)
            assert put_a.status_code == 200, put_a.text
            assert put_a.json()["preferences"] == custom_payload

            page_saved = await client.get("/app", cookies={"aifw_access_token": tok_a})
            assert page_saved.status_code == 200
            assert 'data-nav-layout="sidebar"' in page_saved.text
            assert 'data-container-width="boxed"' in page_saved.text
            assert 'data-nav-style="floating"' in page_saved.text
            assert 'data-offcanvas-style="floating"' in page_saved.text
            assert 'data-theme-base="zinc"' in page_saved.text
            assert 'data-theme-font="system"' in page_saved.text
            assert 'data-theme-font-size="small"' in page_saved.text
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_tabler_theme_preferences_isolated_between_users(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app()
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver") as client:
            hdr_a, _tok_a = await _bootstrap_user(client, "theme-iso-a")
            hdr_b, _tok_b = await _bootstrap_user(client, "theme-iso-b")

            await client.put("/api/v1/workspace/theme-prefs", headers=hdr_a, json={"navLayout": "sidebar", "containerWidth": "boxed"})
            get_b = await client.get("/api/v1/workspace/theme-prefs", headers=hdr_b)
            assert get_b.status_code == 200
            assert get_b.json()["preferences"]["navLayout"] == "navbar"
            assert get_b.json()["preferences"]["containerWidth"] == "default"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_tabler_theme_rejects_invalid_enum_values(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app()
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver") as client:
            hdr_a, _tok_a = await _bootstrap_user(client, "theme-bad")
            bad_put = await client.put(
                "/api/v1/workspace/theme-prefs",
                headers=hdr_a,
                json={"navLayout": "invalid_mode"},
            )
            assert bad_put.status_code == 422
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
