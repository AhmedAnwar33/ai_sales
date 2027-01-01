from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent
from framework.runtime.config import get_settings
from framework.runtime.db import tenant_transaction
from framework.runtime.db_manager import backup_platform_database
from framework.security.rate_limit import LoginRateLimiter
from framework.web.app import create_app
from modules.ai_sales.models import SalesPDPLRecord
from modules.ai_sales.service import AISalesService, make_unsubscribe_token


async def _bootstrap_and_login(client: AsyncClient, slug_prefix: str) -> tuple[str, UUID, UUID, dict[str, str]]:
    slug = f"{slug_prefix}-{uuid4().hex[:6]}"
    email = f"admin-{slug}@test.local"
    pw = "StrongPass#2026"
    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"Org {slug}",
            "admin_email": email,
            "admin_name": "Test Admin",
            "admin_password": pw,
        },
    )
    assert boot.status_code == 200, boot.text
    bdata = boot.json()
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": pw, "org_slug": slug},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return slug, UUID(bdata["org_id"]), UUID(bdata["user_id"]), {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_v18_notifications_rls_event_bus_and_api() -> None:
    app = create_app()
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        _, org_a, user_a, hdr_a = await _bootstrap_and_login(client, "notif-a")
        _, _org_b, _user_b, hdr_b = await _bootstrap_and_login(client, "notif-b")

        # Trigger domain event on EventBus -> NotificationService creates an unread notification in Org A
        await app.state.event_bus.publish(
            DomainEvent(
                name="ai_sales.lead_interested",
                org_id=org_a,
                actor_user_id=user_a,
                payload={"company_name": "شركة الأفق للمقاولات"},
            )
        )

        # Org A sees the unread notification
        res_a = await client.get("/api/v1/notifications", headers=hdr_a)
        assert res_a.status_code == 200, res_a.text
        data_a = res_a.json()
        assert data_a["unread_count"] >= 1
        assert any("شركة الأفق للمقاولات" in item["body"] for item in data_a["items"])

        # Org B MUST NOT see Org A's notification (FORCE RLS)
        res_b = await client.get("/api/v1/notifications", headers=hdr_b)
        assert res_b.status_code == 200
        assert res_b.json()["unread_count"] == 0
        assert res_b.json()["items"] == []

        # Create direct notification + mark one read + mark all read
        created = await client.post(
            "/api/v1/notifications",
            headers=hdr_a,
            json={"title": "تنبيه اختباري", "body": "تفاصيل التنبيه", "kind": "warning", "link_url": "/app"},
        )
        assert created.status_code == 201
        nid = created.json()["id"]

        mark_one = await client.post(f"/api/v1/notifications/{nid}/read", headers=hdr_a)
        assert mark_one.status_code == 200
        assert mark_one.json()["updated"] is True

        mark_all = await client.post("/api/v1/notifications/read-all", headers=hdr_a)
        assert mark_all.status_code == 200
        assert mark_all.json()["unread_count"] == 0


@pytest.mark.asyncio
async def test_v18_error_wizard_html_page_vs_htmx_vs_api() -> None:
    app = create_app()

    @app.get("/_test/v18-boom")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("synthetic programming error")

    @app.get("/_test/v18-user-err")
    async def _user_err() -> dict[str, str]:
        raise AppError("auth.csrf_invalid", status_code=403)

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Browser HTML request hitting 500 programming error -> branded HTML error page with ERR-*
        r500 = await client.get("/_test/v18-boom", headers={"Accept": "text/html"})
        assert r500.status_code == 500
        assert "text/html" in r500.headers["content-type"]
        assert "ERR-" in r500.text
        assert 'data-kind="server_error"' in r500.text

        # 2. Browser HTML request hitting 403 UserError -> branded HTML error page (never raw JSON!)
        r403 = await client.get("/_test/v18-user-err", headers={"Accept": "text/html"})
        assert r403.status_code == 403
        assert "text/html" in r403.headers["content-type"]
        assert "auth.csrf_invalid" in r403.text

        # 3. HTMX request hitting 403 -> JSON + HX-Trigger for Error Wizard dialog
        r_htmx = await client.get(
            "/_test/v18-user-err",
            headers={"Accept": "text/html", "HX-Request": "true"},
        )
        assert r_htmx.status_code == 403
        assert "application/json" in r_htmx.headers["content-type"]
        assert "HX-Trigger" in r_htmx.headers
        assert r_htmx.json()["error_id"].startswith("ERR-")

        # 4. JSON API request -> JSON payload with error_id
        r_json = await client.get("/_test/v18-user-err", headers={"Accept": "application/json"})
        assert r_json.status_code == 403
        assert r_json.json()["code"] == "auth.csrf_invalid"
        assert r_json.json()["error_id"].startswith("ERR-")


@pytest.mark.asyncio
async def test_v18_rfc8058_one_click_unsubscribe_suppresses_and_notifies() -> None:
    app = create_app()
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        _, org_id, user_id, hdr = await _bootstrap_and_login(client, "unsub")
        actor = OrgContext(
            org_id=org_id,
            user_id=user_id,
            role="tenant_admin",
            is_superadmin=True,
            permissions=frozenset({"*:*"}),
        )
        svc = AISalesService(
            app.state.session_factory,
            event_bus=app.state.event_bus,
            chatter=app.state.chatter_service,
            sequences=app.state.sequence_service,
            agent_runtime=app.state.agent_runtime,
            auth_service=app.state.auth_service,
            rag_service=app.state.rag_service,
        )
        lead = await svc.create_lead(
            actor=actor,
            company_name="شركة الدلتا الهندسية",
            domain="delta-eng-test.eg",
            sector="construction",
        )
        token = make_unsubscribe_token(
            org_id=org_id,
            lead_id=UUID(lead["id"]),
            email="optout@delta-eng-test.eg",
            secret=app.state.settings.jwt_secret,
        )

        # RFC 8058 One-Click POST (no auth, no CSRF cookie!)
        post_resp = await client.post(
            f"/public/ai-sales/unsubscribe/{token}",
            data={"List-Unsubscribe": "One-Click"},
            headers={"Accept": "application/json"},
        )
        assert post_resp.status_code == 200, post_resp.text
        assert post_resp.json()["unsubscribed"] is True

        # Verify PDPL suppression row exists in PostgreSQL under FORCE RLS
        async with tenant_transaction(org_id, app.state.session_factory) as session:
            sup = (
                await session.execute(
                    select(SalesPDPLRecord).where(SalesPDPLRecord.contact_identifier == "optout@delta-eng-test.eg")
                )
            ).scalar_one_or_none()
            assert sup is not None
            assert sup.status == "suppressed"

        # GET link in browser renders clean HTML confirmation page
        get_resp = await client.get(f"/public/ai-sales/unsubscribe/{token}", headers={"Accept": "text/html"})
        assert get_resp.status_code == 200
        assert "text/html" in get_resp.headers["content-type"]
        assert "optout@delta-eng-test.eg" in get_resp.text

        # Notification was automatically generated for the tenant
        notifs = await client.get("/api/v1/notifications", headers=hdr)
        assert any(n["source_event"] == "ai_sales.unsubscribe_one_click" for n in notifs.json()["items"])


@pytest.mark.asyncio
async def test_v18_pg_multi_worker_login_rate_limiter_and_backup(tmp_path: Path) -> None:
    app = create_app()
    sf = app.state.session_factory
    worker_a = LoginRateLimiter(max_attempts=2, lockout_seconds=60, ip_max_attempts=10, session_factory=sf)
    worker_b = LoginRateLimiter(max_attempts=2, lockout_seconds=60, ip_max_attempts=10, session_factory=sf)

    email = f"ratelimit-{uuid4().hex[:8]}@test.local"
    ip = "198.51.100.42"

    # Worker A records 2 failures -> persisted in PostgreSQL auth_login_attempts
    await worker_a.check_allowed_async(email=email, client_ip=ip)
    await worker_a.record_failure_async(email=email, client_ip=ip)
    await worker_a.record_failure_async(email=email, client_ip=ip)

    # Separate Worker B sees the lockout immediately!
    with pytest.raises(AppError) as exc:
        await worker_b.check_allowed_async(email=email, client_ip=ip)
    assert exc.value.status_code == 429
    assert exc.value.code == "auth.rate_limited"

    # Success on Worker B clears lockout across both workers
    await worker_b.record_success_async(email=email, client_ip=ip)
    await worker_a.check_allowed_async(email=email, client_ip=ip)

    # Real pg_dump backup test on the active test database
    cfg = get_settings()
    created_dump = backup_platform_database(cfg, db_name=cfg.active_db_name, output_dir=tmp_path)
    assert created_dump.is_file()
    assert created_dump.stat().st_size > 100
