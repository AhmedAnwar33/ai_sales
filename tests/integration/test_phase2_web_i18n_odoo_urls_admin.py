from __future__ import annotations

import httpx
import pytest
from sqlalchemy import update

from framework.runtime.config import Settings
from framework.runtime.db import admin_transaction, make_async_engine, make_session_factory
from framework.security.models import User
from framework.web.app import create_app


@pytest.mark.integration
async def test_phase2_odoo18_dual_mode_urls_i18n_fallback_and_admin_isolation(migrated_test_db: str) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="phase2-integration-secret-0123456789-abcdef",
        _env_file=None,
    )
    app = create_app(cfg)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test", follow_redirects=False) as client:
        # 1. Static CSS asset works
        css_res = await client.get("/static/css/platform.css")
        assert css_res.status_code == 200
        assert "table-wrapper" in css_res.text

        # 2. Unauthenticated /app/* redirects cleanly with ?next= (and HX-Redirect for HTMX)
        redir = await client.get("/app/users?view=kanban&q=admin")
        assert redir.status_code == 302
        assert redir.headers["location"] == "/auth/login?next=%2Fapp%2Fusers%3Fview%3Dkanban%26q%3Dadmin"

        htmx_redir = await client.get("/app/users", headers={"HX-Request": "true"})
        assert htmx_redir.status_code == 204
        assert htmx_redir.headers["hx-redirect"] == "/auth/login?next=%2Fapp%2Fusers"

        # 3. Bootstrap a dedicated org & sign in via HTML form POST /auth/login
        boot = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_slug": "phase2-web",
                "org_name": "Phase 2 Web Co",
                "admin_email": "webadmin@phase2.eg",
                "admin_name": "Web Admin",
                "admin_password": "WebPassword#2026",
            },
        )
        assert boot.status_code == 200, boot.text
        admin_user_id = boot.json()["user_id"]

        login_get = await client.get("/auth/login?next=/app/users?view=kanban")
        assert login_get.status_code == 200
        assert 'autocomplete="current-password"' in login_get.text
        assert 'lang="ar" dir="rtl"' in login_get.text

        login_post = await client.post(
            "/auth/login",
            data={
                "email": "webadmin@phase2.eg",
                "password": "WebPassword#2026",
                "org_slug": "phase2-web",
                "next": "/app/users?view=kanban",
            },
        )
        assert login_post.status_code == 303
        assert login_post.headers["location"] == "/app/users?view=kanban"
        assert "aifw_access_token" in client.cookies

        # 4. Full SSR (F5 direct deep-link) -> full HTML document, RTL Arabic default, Vary header
        ssr_list = await client.get("/app/users?view=kanban&page=2")
        assert ssr_list.status_code == 200
        assert "<!doctype html>" in ssr_list.text.lower()
        assert 'lang="ar" dir="rtl"' in ssr_list.text
        assert 'data-view-mode="kanban"' in ssr_list.text
        assert "المستخدمون" in ssr_list.text
        assert "webadmin@phase2.eg" in ssr_list.text
        vary_tokens = {t.strip().lower() for t in ssr_list.headers.get("vary", "").split(",")}
        assert {"hx-request", "accept-language"}.issubset(vary_tokens)

        # 5. HTMX Partial (HX-Request: true) -> partial + OOB title/breadcrumbs/nav + HX-Push-Url
        htmx_list = await client.get("/app/users?view=list", headers={"HX-Request": "true"})
        assert htmx_list.status_code == 200
        assert "<!doctype html>" not in htmx_list.text.lower()
        assert 'hx-swap-oob="true"' in htmx_list.text
        assert 'id="app-main"' in htmx_list.text
        assert htmx_list.headers.get("hx-push-url") == "/app/users?view=list"
        vary_htmx = {t.strip().lower() for t in htmx_list.headers.get("vary", "").split(",")}
        assert {"hx-request", "accept-language"}.issubset(vary_htmx)

        # 6. Creation view (/app/users/new) & Deep-link Detail view (/app/users/<id>)
        create_res = await client.get("/app/users/new")
        assert create_res.status_code == 200
        assert 'data-form-mode="create"' in create_res.text

        detail_res = await client.get(f"/app/users/{admin_user_id}")
        assert detail_res.status_code == 200
        assert 'data-form-mode="detail"' in detail_res.text
        assert "webadmin@phase2.eg" in detail_res.text

        # 7. Automatic fallback action URL (no custom `path` declared)
        auto_action_res = await client.get("/app/action-core-system-info")
        assert auto_action_res.status_code == 200
        assert 'data-action-id="core.system_info"' in auto_action_res.text

        # 8. Server-Side SPA Fallback: unmatched /app/* serves app shell (200, NOT raw 404)
        spa_fallback = await client.get("/app/nonexistent/deep/route/42")
        assert spa_fallback.status_code == 200
        assert "<!doctype html>" in spa_fallback.text.lower()
        assert 'data-fallback-path="/app/nonexistent/deep/route/42"' in spa_fallback.text
        assert 'id="app-nav"' in spa_fallback.text

        # 9. Language switching ar (RTL) <-> en (LTR)
        switch_en = await client.get("/set-lang/en?next=/app/users")
        assert switch_en.status_code == 303
        assert switch_en.headers["location"] == "/app/users"

        en_page = await client.get("/app/users")
        assert en_page.status_code == 200
        assert 'lang="en" dir="ltr"' in en_page.text
        assert "Users" in en_page.text

        ar_override = await client.get("/app/users?lang=ar")
        assert ar_override.status_code == 200
        assert 'lang="ar" dir="rtl"' in ar_override.text
        assert "المستخدمون" in ar_override.text

        # 10. Isolated /admin (Starlette-Admin): blocks unauthenticated & non-superadmin, allows superadmin
        admin_anon = await client.get("/admin/")
        assert admin_anon.status_code in {302, 303}
        assert "/admin/login" in admin_anon.headers["location"]

        admin_login_page = await client.get("/admin/login")
        assert admin_login_page.status_code == 200
        csrf_token = client.cookies.get("starlette_admin_csrftoken", "")
        assert csrf_token

        # Regular tenant_admin (is_superadmin=False) MUST be rejected from /admin
        admin_denied = await client.post(
            "/admin/login",
            data={
                "username": "webadmin@phase2.eg",
                "password": "WebPassword#2026",
                "csrftoken": csrf_token,
            },
        )
        assert admin_denied.status_code == 400

        # Promote user to superadmin via admin_engine and verify /admin login succeeds
        admin_engine = make_async_engine(cfg.database_admin_url, cfg=cfg)
        admin_sf = make_session_factory(admin_engine)
        try:
            async with admin_transaction(admin_sf) as session:
                await session.execute(
                    update(User).where(User.email == "webadmin@phase2.eg").values(is_superadmin=True)
                )
        finally:
            await admin_engine.dispose()

        admin_ok = await client.post(
            "/admin/login",
            data={
                "username": "webadmin@phase2.eg",
                "password": "WebPassword#2026",
                "csrftoken": csrf_token,
            },
        )
        assert admin_ok.status_code == 303
        admin_home = await client.get("/admin/")
        assert admin_home.status_code == 200
        assert "AI-First Platform Admin" in admin_home.text

        # 11. Verify /admin/membership/create form renders User & Organization selectors (no 500!)
        mem_create_page = await client.get("/admin/membership/create")
        assert mem_create_page.status_code == 200
        assert "user" in mem_create_page.text.lower()
        assert "organization" in mem_create_page.text.lower()

        # Submitting empty membership form MUST return 422 validation error (NEVER 500 Internal Server Error!)
        mem_invalid = await client.post(
            "/admin/membership/create",
            data={"role": "member", "csrftoken": csrf_token},
        )
        assert mem_invalid.status_code == 422

        # 12. Verify Odoo-style Error & Validation Wizard on HTMX invalid contact submission
        app_csrf = client.cookies.get("aifw_csrftoken", "")
        bad_contact = await client.post(
            "/app/contacts/new",
            headers={"HX-Request": "true", "X-CSRF-Token": app_csrf},
            data={"full_name": "A", "email": "not-an-email", "stage": "lead"},
        )
        assert bad_contact.status_code == 422
        assert "aifw:error-wizard" in bad_contact.headers.get("hx-trigger", "")
        err_json = bad_contact.json()
        assert err_json["kind"] == "validation_error"
        assert len(err_json["fields"]) == 2

        # 13. Verify Live Theme Customizer Drawer & dark-mode meta are present in /app
        app_home = await client.get("/app")
        assert app_home.status_code == 200
        assert 'id="aifw-theme-drawer"' in app_home.text
        assert 'id="aifw-error-wizard"' in app_home.text
        assert '<meta name="color-scheme" content="light dark">' in app_home.text
