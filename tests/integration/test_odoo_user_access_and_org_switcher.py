from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select, update

from framework.runtime.config import Settings
from framework.runtime.db import admin_transaction, make_async_engine, make_session_factory
from framework.security.models import User
from framework.web.app import create_app


@pytest.mark.integration
async def test_odoo_style_user_form_multi_company_module_permissions_and_org_switcher(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="odoo-user-access-test-secret-0123456789-abcdef",
        _env_file=None,
    )
    app = create_app(cfg)
    transport = httpx.ASGITransport(app=app)

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test", follow_redirects=False) as client:
            # 1. Bootstrap 3 organizations (Org 1, Org 2, Org 3)
            org1 = (
                await client.post(
                    "/api/v1/auth/bootstrap",
                    json={
                        "org_slug": "group-hq",
                        "org_name": "Group HQ",
                        "admin_email": "boss@grouphq.eg",
                        "admin_name": "Group Boss",
                        "admin_password": "Password#1234",
                    },
                )
            ).json()
            org2 = (
                await client.post(
                    "/api/v1/auth/bootstrap",
                    json={
                        "org_slug": "branch-ksa",
                        "org_name": "Branch KSA",
                        "admin_email": "boss2@branchksa.sa",
                        "admin_name": "Branch Admin",
                        "admin_password": "Password#1234",
                    },
                )
            ).json()
            org3 = (
                await client.post(
                    "/api/v1/auth/bootstrap",
                    json={
                        "org_slug": "external-co",
                        "org_name": "External Co",
                        "admin_email": "boss3@external.eg",
                        "admin_name": "External Admin",
                        "admin_password": "Password#1234",
                    },
                )
            ).json()

            # Promote boss@grouphq.eg to superadmin so they can assign multi-company access
            admin_engine = make_async_engine(cfg.database_admin_url, cfg=cfg)
            admin_sf = make_session_factory(admin_engine)
            try:
                async with admin_transaction(admin_sf) as session:
                    await session.execute(
                        update(User).where(User.email == "boss@grouphq.eg").values(is_superadmin=True)
                    )
            finally:
                await admin_engine.dispose()

            # Login via web form as superadmin
            login_boss = await client.post(
                "/auth/login",
                data={"email": "boss@grouphq.eg", "password": "Password#1234", "org_slug": "group-hq"},
            )
            assert login_boss.status_code == 303

            # 2. Open Odoo-style /app/users/new -> verify tabs & dynamic module permissions
            new_form = await client.get("/app/users/new")
            assert new_form.status_code == 200
            assert "الشركات المسموح بها" in new_form.text
            assert "صلاحيات الوحدات" in new_form.text
            assert "contacts:read" in new_form.text
            assert "contacts:write" in new_form.text
            assert "odoo:sync" in new_form.text
            assert "hitl:approve" in new_form.text
            assert "Group HQ" in new_form.text
            assert "Branch KSA" in new_form.text

            # 3. Create multi-company user in ONE Odoo-style submit:
            #    - Assigned to Org 1 (member) + Org 2 (viewer) with job_title & department
            #    - Custom per-user permissions: ONLY contacts:read + agents:run (contacts:write UNCHECKED!)
            create_res = await client.post(
                "/app/users/new",
                headers={"HX-Request": "true", "X-CSRF-Token": client.cookies.get("aifw_csrftoken", "")},
                data={
                    "full_name": "Mona El-Sayed",
                    "email": "mona@grouphq.eg",
                    "phone": "+201099887766",
                    "locale": "ar",
                    "timezone": "Africa/Cairo",
                    "password": "MonaPass#2026",
                    "is_active": "on",
                    "org_ids": [org1["org_id"], org2["org_id"]],
                    "default_org_id": org1["org_id"],
                    f"role_{org1['org_id']}": "member",
                    f"job_title_{org1['org_id']}": "Senior Accountant",
                    f"department_{org1['org_id']}": "Finance",
                    f"role_{org2['org_id']}": "viewer",
                    f"job_title_{org2['org_id']}": "Auditor",
                    f"department_{org2['org_id']}": "Audit",
                    "customize_permissions": "on",
                    "perm": ["contacts:read", "agents:run"],
                },
            )
            assert create_res.status_code == 204, create_res.text
            redirect_url = create_res.headers["hx-redirect"]
            assert redirect_url.startswith("/app/users/")

            # Re-open user detail form and verify saved multi-company & custom permissions rendered
            detail_form = await client.get(redirect_url)
            assert detail_form.status_code == 200
            assert "Mona El-Sayed" in detail_form.text
            assert "Senior Accountant" in detail_form.text
            assert "+201099887766" in detail_form.text

            # Verify Odoo-style ORM One2many (`user.memberships`) & Many2many (`user.allowed_organizations`)
            created_uid = redirect_url.rsplit("/", 1)[-1]
            verify_engine = make_async_engine(cfg.database_admin_url, cfg=cfg)
            verify_sf = make_session_factory(verify_engine)
            try:
                async with admin_transaction(verify_sf) as session:
                    mona_orm = (
                        await session.execute(select(User).where(User.email == "mona@grouphq.eg"))
                    ).scalar_one()
                    assert len(mona_orm.memberships) == 2
                    assert {o.slug for o in mona_orm.allowed_organizations} == {"group-hq", "branch-ksa"}
            finally:
                await verify_engine.dispose()

            # Verify Two-Level Sync (/app <-> /admin): login to /admin and see Mona created from /app!
            await client.get("/admin/login")
            csrf = client.cookies.get("starlette_admin_csrftoken", "")
            admin_login = await client.post(
                "/admin/login",
                data={"username": "boss@grouphq.eg", "password": "Password#1234", "csrftoken": csrf},
            )
            assert admin_login.status_code == 303

            admin_detail = await client.get(f"/admin/user/detail?pk={created_uid}")
            assert admin_detail.status_code == 200
            assert "Mona El-Sayed" in admin_detail.text
            assert "+201099887766" in admin_detail.text
            assert "Group HQ" in admin_detail.text
            assert "Branch KSA" in admin_detail.text

            # Edit Mona's phone from /admin -> verify it immediately syncs back to /app/users/<id>!
            admin_edit_page = await client.get(f"/admin/user/edit?pk={created_uid}")
            assert admin_edit_page.status_code == 200
            # Extract existing password_hash or submit edit preserving credentials
            verify_engine2 = make_async_engine(cfg.database_admin_url, cfg=cfg)
            verify_sf2 = make_session_factory(verify_engine2)
            try:
                async with admin_transaction(verify_sf2) as session:
                    mona_row = (
                        await session.execute(select(User).where(User.email == "mona@grouphq.eg"))
                    ).scalar_one()
                    existing_hash = mona_row.password_hash
            finally:
                await verify_engine2.dispose()

            admin_edit_post = await client.post(
                f"/admin/user/edit?pk={created_uid}",
                data={
                    "email": "mona@grouphq.eg",
                    "full_name": "Mona El-Sayed Updated",
                    "password_hash": existing_hash,
                    "phone": "+201055554444",
                    "avatar_url": "",
                    "locale": "ar",
                    "timezone": "Africa/Cairo",
                    "is_active": "on",
                    "csrftoken": csrf,
                },
            )
            assert admin_edit_post.status_code == 303

            app_after_admin_edit = await client.get(redirect_url)
            assert app_after_admin_edit.status_code == 200
            assert "Mona El-Sayed Updated" in app_after_admin_edit.text
            assert "+201055554444" in app_after_admin_edit.text

        # 4. Login as Mona in a fresh client -> verify per-user PyCasbin override + Org Switcher!
        async with httpx.AsyncClient(transport=transport, base_url="http://test", follow_redirects=False) as mona_client:
            login_mona = await mona_client.post(
                "/auth/login",
                data={"email": "mona@grouphq.eg", "password": "MonaPass#2026", "org_slug": "group-hq"},
            )
            assert login_mona.status_code == 303

            # Top-bar Org Switcher shows BOTH Group HQ and Branch KSA
            dash = await mona_client.get("/app")
            assert dash.status_code == 200
            assert 'action="/switch-org"' in dash.text
            assert "Group HQ" in dash.text
            assert "Branch KSA" in dash.text

            # Custom PyCasbin check: contacts:read ALLOWED (200), contacts:write DENIED (403)!
            assert (await mona_client.get("/api/v1/contacts")).status_code == 200
            write_denied = await mona_client.post(
                "/api/v1/contacts",
                json={"full_name": "Blocked Lead", "email": "blocked@test.eg"},
            )
            assert write_denied.status_code == 403

            # Switch active organization to Branch KSA via POST /switch-org
            mona_csrf = mona_client.cookies.get("aifw_csrftoken", "")
            sw_ok = await mona_client.post(
                "/switch-org",
                headers={"X-CSRF-Token": mona_csrf},
                data={"org_id": org2["org_id"], "next": "/app"},
            )
            assert sw_ok.status_code == 303
            me_after = await mona_client.get("/api/v1/auth/me")
            assert me_after.status_code == 200
            assert me_after.json()["org_id"] == org2["org_id"]
            assert me_after.json()["role"] == "viewer"

            # Attempting to switch to unauthorized Org 3 MUST fail with 403!
            sw_denied = await mona_client.post(
                "/switch-org",
                headers={"X-CSRF-Token": mona_csrf},
                data={"org_id": org3["org_id"], "next": "/app"},
            )
            assert sw_denied.status_code == 403
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
