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


@pytest.mark.asyncio
async def test_tabler_theme_defaults_server_persistence_ssr_and_isolation() -> None:
    app = create_app()
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        hdr_a, tok_a = await _bootstrap_user(client, "theme-a")
        hdr_b, _tok_b = await _bootstrap_user(client, "theme-b")

        # 1. Default preferences for a brand-new user MUST be Horizontal Navbar + Sticky + Default width
        get_a = await client.get("/api/v1/workspace/theme-prefs", headers=hdr_a)
        assert get_a.status_code == 200, get_a.text
        prefs_a = get_a.json()["preferences"]
        assert prefs_a["navLayout"] == "navbar"
        assert prefs_a["navbarBehavior"] == "sticky"
        assert prefs_a["containerWidth"] == "default"
        assert prefs_a["navStyle"] == "attached"
        assert prefs_a["offcanvasStyle"] == "attached"
        assert prefs_a["fontSize"] == "medium"

        # 2. Full SSR /app render injects default data-nav-layout="navbar", footer credit, and ONLY highlights Dashboard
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
        # Active page highlight bug guard: inside #app-nav on /app ONLY Dashboard has aria-current="page"
        nav_html_default = page_default.text.split('<nav id="app-nav"', 1)[1].split("</nav>", 1)[0]
        assert nav_html_default.count('aria-current="page"') == 1

        # Opening a URL-only menu screen (/app/ai-sales-dashboard) highlights ONLY that item inside #app-nav
        page_cockpit = await client.get("/app/ai-sales-dashboard", cookies={"aifw_access_token": tok_a})
        assert page_cockpit.status_code == 200
        nav_html_cockpit = page_cockpit.text.split('<nav id="app-nav"', 1)[1].split("</nav>", 1)[0]
        assert nav_html_cockpit.count('aria-current="page"') == 1
        assert "is-group-active" in nav_html_cockpit

        # 3. Persist custom Tabler settings to User A's account in PostgreSQL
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

        # 4. Subsequent SSR /app render for User A immediately reflects server-saved attributes (Zero FOUC)
        page_saved = await client.get("/app", cookies={"aifw_access_token": tok_a})
        assert page_saved.status_code == 200
        assert 'data-nav-layout="sidebar"' in page_saved.text
        assert 'data-container-width="boxed"' in page_saved.text
        assert 'data-nav-style="floating"' in page_saved.text
        assert 'data-offcanvas-style="floating"' in page_saved.text
        assert 'data-theme-base="zinc"' in page_saved.text
        assert 'data-theme-font="system"' in page_saved.text
        assert 'data-theme-font-size="small"' in page_saved.text

        # 5. User B remains completely isolated with default Navbar settings
        get_b = await client.get("/api/v1/workspace/theme-prefs", headers=hdr_b)
        assert get_b.status_code == 200
        assert get_b.json()["preferences"]["navLayout"] == "navbar"
        assert get_b.json()["preferences"]["containerWidth"] == "default"

        # 6. Invalid enum values are rejected with 422 Validation Error
        bad_put = await client.put(
            "/api/v1/workspace/theme-prefs",
            headers=hdr_a,
            json={"navLayout": "invalid_mode"},
        )
        assert bad_put.status_code == 422
