from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update

from framework.runtime.config import Settings
from framework.runtime.db import admin_transaction, make_async_engine, make_session_factory
from framework.security.models import User
from framework.web.app import create_app


def _make_cfg(migrated_test_db: str) -> Settings:
    return Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="phase2-integration-secret-0123456789-abcdef",
        _env_file=None,  # type: ignore[call-arg]
    )


async def _bootstrap_and_web_login(
    client: httpx.AsyncClient,
    *,
    prefix: str,
    next_url: str = "/app",
) -> tuple[str, str, str]:
    tag = uuid4().hex[:6]
    slug = f"{prefix}-{tag}"
    email = f"webadmin-{tag}@{prefix}.eg"
    pw = "WebPassword#2026"
    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"Phase 2 Web {tag}",
            "admin_email": email,
            "admin_name": "Web Admin",
            "admin_password": pw,
        },
    )
    assert boot.status_code == 200, boot.text
    admin_user_id = boot.json()["user_id"]

    login_get = await client.get(f"/auth/login?next={next_url}")
    assert login_get.status_code == 200
    assert 'autocomplete="current-password"' in login_get.text
    assert 'lang="ar" dir="rtl"' in login_get.text

    login_post = await client.post(
        "/auth/login",
        data={"email": email, "password": pw, "org_slug": slug, "next": next_url},
    )
    assert login_post.status_code == 303
    assert login_post.headers["location"] == next_url
    assert "aifw_access_token" in client.cookies
    return admin_user_id, email, pw


@pytest.mark.integration
async def test_static_assets_and_unauthenticated_redirects(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=False
        ) as client:
            css_res = await client.get("/static/css/platform.css")
            assert css_res.status_code == 200
            assert "table-wrapper" in css_res.text

            redir = await client.get("/app/users?view=kanban&q=admin")
            assert redir.status_code == 302
            assert redir.headers["location"] == "/auth/login?next=%2Fapp%2Fusers%3Fview%3Dkanban%26q%3Dadmin"

            htmx_redir = await client.get("/app/users", headers={"HX-Request": "true"})
            assert htmx_redir.status_code == 204
            assert htmx_redir.headers["hx-redirect"] == "/auth/login?next=%2Fapp%2Fusers"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_dual_mode_ssr_htmx_deep_links_and_spa_fallback(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=False
        ) as client:
            admin_user_id, email, _pw = await _bootstrap_and_web_login(
                client, prefix="p2ssr", next_url="/app/users?view=kanban"
            )

            ssr_list = await client.get("/app/users?view=kanban&page=2")
            assert ssr_list.status_code == 200
            assert "<!doctype html>" in ssr_list.text.lower()
            assert 'lang="ar" dir="rtl"' in ssr_list.text
            assert 'data-view-mode="kanban"' in ssr_list.text
            assert "المستخدمون" in ssr_list.text
            assert email in ssr_list.text
            vary_tokens = {t.strip().lower() for t in ssr_list.headers.get("vary", "").split(",")}
            assert {"hx-request", "accept-language"}.issubset(vary_tokens)

            htmx_list = await client.get("/app/users?view=list", headers={"HX-Request": "true"})
            assert htmx_list.status_code == 200
            assert "<!doctype html>" not in htmx_list.text.lower()
            assert 'hx-swap-oob="true"' in htmx_list.text
            assert 'id="app-main"' in htmx_list.text
            assert htmx_list.headers.get("hx-push-url") == "/app/users?view=list"
            vary_htmx = {t.strip().lower() for t in htmx_list.headers.get("vary", "").split(",")}
            assert {"hx-request", "accept-language"}.issubset(vary_htmx)

            create_res = await client.get("/app/users/new")
            assert create_res.status_code == 200
            assert 'data-form-mode="create"' in create_res.text

            detail_res = await client.get(f"/app/users/{admin_user_id}")
            assert detail_res.status_code == 200
            assert 'data-form-mode="detail"' in detail_res.text
            assert email in detail_res.text

            auto_action_res = await client.get("/app/action-core-system-info")
            assert auto_action_res.status_code == 200
            assert 'data-action-id="core.system_info"' in auto_action_res.text

            spa_fallback = await client.get("/app/nonexistent/deep/route/42")
            assert spa_fallback.status_code == 200
            assert "<!doctype html>" in spa_fallback.text.lower()
            assert 'data-fallback-path="/app/nonexistent/deep/route/42"' in spa_fallback.text
            assert 'id="app-nav"' in spa_fallback.text
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_language_switching_error_wizard_and_theme_drawer(migrated_test_db: str) -> None:
    app = create_app(_make_cfg(migrated_test_db))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=False
        ) as client:
            await _bootstrap_and_web_login(client, prefix="p2i18n")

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

            app_home = await client.get("/app")
            assert app_home.status_code == 200
            assert 'id="aifw-theme-drawer"' in app_home.text
            assert 'id="aifw-error-wizard"' in app_home.text
            assert '<meta name="color-scheme" content="light dark">' in app_home.text
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_starlette_admin_superadmin_isolation_and_validation(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    app = create_app(cfg)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=False
        ) as client:
            _uid, email, pw = await _bootstrap_and_web_login(client, prefix="p2adm")

            admin_anon = await client.get("/admin/")
            assert admin_anon.status_code in {302, 303}
            assert "/admin/login" in admin_anon.headers["location"]

            admin_login_page = await client.get("/admin/login")
            assert admin_login_page.status_code == 200
            csrf_token = client.cookies.get("starlette_admin_csrftoken", "")
            assert csrf_token

            admin_denied = await client.post(
                "/admin/login",
                data={"username": email, "password": pw, "csrftoken": csrf_token},
            )
            assert admin_denied.status_code == 400

            admin_engine = make_async_engine(cfg.database_admin_url, cfg=cfg)
            admin_sf = make_session_factory(admin_engine)
            try:
                async with admin_transaction(admin_sf) as session:
                    await session.execute(update(User).where(User.email == email).values(is_superadmin=True))
            finally:
                await admin_engine.dispose()

            admin_ok = await client.post(
                "/admin/login",
                data={"username": email, "password": pw, "csrftoken": csrf_token},
            )
            assert admin_ok.status_code == 303
            admin_home = await client.get("/admin/")
            assert admin_home.status_code == 200
            assert "AI-First Platform Admin" in admin_home.text

            mem_create_page = await client.get("/admin/membership/create")
            assert mem_create_page.status_code == 200
            assert "user" in mem_create_page.text.lower()
            assert "organization" in mem_create_page.text.lower()

            mem_invalid = await client.post(
                "/admin/membership/create",
                data={"role": "member", "csrftoken": csrf_token},
            )
            assert mem_invalid.status_code == 422
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
