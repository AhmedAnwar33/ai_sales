from __future__ import annotations

from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from framework.kernel.events import DomainEvent
from framework.runtime.config import Settings
from framework.runtime.db import make_async_engine, make_session_factory, unscoped_transaction
from framework.web.app import create_app
from modules.contacts_demo.models import Contact


@pytest.mark.integration
async def test_phase3_contacts_demo_module_crud_rls_events_i18n_and_web(migrated_test_db: str) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="phase3-integration-secret-0123456789-abcdef",
        _env_file=None,
    )
    app = create_app(cfg)
    fired_events: list[DomainEvent] = []

    async def _on_created(ev: DomainEvent) -> None:
        fired_events.append(ev)

    app.state.event_bus.subscribe("contacts.created", _on_created)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", follow_redirects=False) as client:
        # 1. Health confirms dynamic module loading
        health = await client.get("/health")
        assert health.status_code == 200
        assert "contacts_demo" in health.json()["modules"]

        # 2. Bootstrap two isolated organizations
        org_a = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_slug": "crm-alpha",
                "org_name": "CRM Alpha",
                "admin_email": "alpha@crm.eg",
                "admin_name": "Alpha Admin",
                "admin_password": "Password#1234",
            },
        )
        assert org_a.status_code == 200, org_a.text
        org_a_id = UUID(org_a.json()["org_id"])

        org_b = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_slug": "crm-beta",
                "org_name": "CRM Beta",
                "admin_email": "beta@crm.sa",
                "admin_name": "Beta Admin",
                "admin_password": "Password#5678",
            },
        )
        assert org_b.status_code == 200, org_b.text

        login_a = await client.post(
            "/api/v1/auth/login",
            json={"email": "alpha@crm.eg", "password": "Password#1234", "org_slug": "crm-alpha"},
        )
        token_a = login_a.json()["access_token"]
        headers_a = {"Authorization": f"Bearer {token_a}"}

        login_b = await client.post(
            "/api/v1/auth/login",
            json={"email": "beta@crm.sa", "password": "Password#5678", "org_slug": "crm-beta"},
        )
        headers_b = {"Authorization": f"Bearer {login_b.json()['access_token']}"}

        # 3. Create contact via module API -> publishes DomainEvent & persists under FORCE RLS
        create_api = await client.post(
            "/api/v1/contacts",
            headers=headers_a,
            json={
                "full_name": "Eng. Tarek Mansour",
                "email": "tarek@oracon.eg",
                "company": "Oracon Contracting",
                "stage": "qualified",
            },
        )
        assert create_api.status_code == 201, create_api.text
        contact_id = create_api.json()["id"]
        assert len(fired_events) == 1
        assert fired_events[0].org_id == org_a_id
        assert fired_events[0].payload["email"] == "tarek@oracon.eg"

        # 4. Create contact via Odoo 18+ Web Form POST /app/contacts/new
        web_new_get = await client.get("/app/contacts/new", headers=headers_a)
        assert web_new_get.status_code == 200
        assert "جهات الاتصال" in web_new_get.text
        assert 'action="/app/contacts/new"' in web_new_get.text

        web_new_post = await client.post(
            "/app/contacts/new",
            headers=headers_a,
            data={
                "full_name": "Nadia Hassan",
                "email": "nadia@nilebuild.eg",
                "company": "Nile Build",
                "stage": "lead",
            },
        )
        assert web_new_post.status_code == 303
        assert web_new_post.headers["location"].startswith("/app/contacts/")

        # 5. Odoo 18+ /app/contacts SSR (Arabic & English module i18n) + HTMX Partial + Detail view
        ar_list = await client.get("/app/contacts", headers=headers_a)
        assert ar_list.status_code == 200
        assert "جهات الاتصال" in ar_list.text
        assert "Eng. Tarek Mansour" in ar_list.text
        assert "Nadia Hassan" in ar_list.text

        en_list = await client.get("/app/contacts?lang=en", headers=headers_a)
        assert en_list.status_code == 200
        assert "Contacts" in en_list.text

        # Test Many2one (owner_id), Many2many (tag_ids), and One2many (activities) end-to-end!
        tags_res = await client.get("/api/v1/contacts/tags", headers=headers_a)
        assert tags_res.status_code == 200
        tags = tags_res.json()["tags"]
        assert len(tags) >= 4
        selected_tag_ids = [tags[0]["id"], tags[1]["id"]]

        update_res = await client.post(
            f"/app/contacts/{contact_id}",
            headers={**headers_a, "HX-Request": "true"},
            data={
                "full_name": "Eng. Tarek Mansour",
                "email": "tarek@oracon.eg",
                "company": "Oracon Contracting",
                "stage": "customer",
                "owner_id": org_a.json()["user_id"],
                "tag_ids": selected_tag_ids,
                "notes": "Key strategic account",
            },
        )
        assert update_res.status_code == 204

        act_res = await client.post(
            f"/app/contacts/{contact_id}/activities",
            headers={**headers_a, "HX-Request": "true"},
            data={"activity_type": "meeting", "summary": "Executive demo meeting in Cairo"},
        )
        assert act_res.status_code == 204

        detail_view = await client.get(f"/app/contacts/{contact_id}", headers=headers_a)
        assert detail_view.status_code == 200
        assert "tarek@oracon.eg" in detail_view.text
        assert "o-form-sheet" in detail_view.text
        assert "Executive demo meeting in Cairo" in detail_view.text
        assert "Alpha Admin" in detail_view.text
        assert tags[0]["name"] in detail_view.text

        # 5b. Declarative ListView, Quick Filter, KanbanView, and Drag & Drop move-stage under FORCE RLS
        list_html = await client.get("/app/contacts?view=list", headers=headers_a)
        assert list_html.status_code == 200
        assert 'data-view-id="contacts_demo.contact_list"' in list_html.text
        assert "Eng. Tarek Mansour" in list_html.text

        kanban_html = await client.get("/app/contacts?view=kanban", headers=headers_a)
        assert kanban_html.status_code == 200
        assert 'data-view-id="contacts_demo.contact_kanban"' in kanban_html.text
        assert 'data-draggable="true"' in kanban_html.text
        assert f"/app/contacts/{contact_id}/move-stage" in kanban_html.text

        move_res = await client.post(
            f"/app/contacts/{contact_id}/move-stage",
            headers={**headers_a, "HX-Request": "true"},
            data={"stage": "customer"},
        )
        assert move_res.status_code == 200
        assert move_res.json()["stage"] == "customer"

        # Cross-tenant move-stage attempt blocked cleanly by FORCE RLS (404)
        move_cross = await client.post(
            f"/app/contacts/{contact_id}/move-stage",
            headers={**headers_b, "HX-Request": "true"},
            data={"stage": "lead"},
        )
        assert move_cross.status_code == 404

        filtered_customer = await client.get("/app/contacts?view=list&stage=customer", headers=headers_a)
        assert filtered_customer.status_code == 200
        assert "Eng. Tarek Mansour" in filtered_customer.text

        # 6. Cross-Tenant FORCE RLS Isolation Proof on Module Table
        org_b_list = await client.get("/api/v1/contacts", headers=headers_b)
        assert org_b_list.status_code == 200
        assert org_b_list.json()["contacts"] == []

        org_b_get = await client.get(f"/api/v1/contacts/{contact_id}", headers=headers_b)
        assert org_b_get.status_code == 404

        engine = make_async_engine(migrated_test_db, cfg=cfg)
        sf = make_session_factory(engine)
        try:
            async with unscoped_transaction(sf) as session:
                assert (await session.execute(select(Contact))).scalars().all() == []
        finally:
            await engine.dispose()


@pytest.mark.integration
async def test_phase3_disabling_or_removing_contacts_demo_keeps_core_100_percent_healthy(
    migrated_test_db: str,
    tmp_path: Path,
) -> None:
    """
    Phase 3 Golden Acceptance Gate:
    Disabling OR physically removing `modules/contacts_demo` leaves Core running with 0 errors.
    """
    for mode_cfg in (
        Settings(
            app_env="test",
            database_url=migrated_test_db,
            disabled_modules="contacts_demo",
            jwt_secret="phase3-disabled-secret-0123456789-abcdef",
            _env_file=None,
        ),
        Settings(
            app_env="test",
            database_url=migrated_test_db,
            modules_dir=str(tmp_path),  # Empty modules directory (simulating deleted module)
            jwt_secret="phase3-deleted-secret-0123456789-abcdef",
            _env_file=None,
        ),
    ):
        app = create_app(mode_cfg)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert "contacts_demo" not in health.json()["modules"]
            if mode_cfg.modules_dir == str(tmp_path):
                assert health.json()["modules"] == []

            # Module API route is absent (404), core routes still work cleanly
            assert (await client.get("/api/v1/contacts")).status_code == 404

            # Authenticate with existing org from earlier test or login route still works
            login_page = await client.get("/auth/login")
            assert login_page.status_code == 200
