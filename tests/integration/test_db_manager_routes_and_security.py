from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

import framework.web.routes_db_manager as db_mgr_routes
from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings
from framework.runtime.db_manager import (
    backup_platform_database,
    drop_platform_database,
    ensure_runtime_role_grants,
    hash_master_password,
    restore_platform_database,
)
from framework.web.app import create_app


@pytest.mark.integration
async def test_db_manager_disabled_in_production_returns_404_and_hides_links(
    migrated_test_db: str,
) -> None:
    assert migrated_test_db
    base = get_settings()
    prod_cfg = base.model_copy(
        update={
            "app_env": "production",
            "list_db": None,
            "jwt_secret": "prod_test_jwt_secret_minimum_32_characters_long_2027",
            "fernet_master_key": Fernet.generate_key().decode("ascii"),
            "admin_passwd": hash_master_password("ProdMaster#2027"),
            "database_url": base.database_url.replace("change_me_", "real_"),
            "database_owner_url": base.database_owner_url.replace("change_me_", "real_"),
            "database_admin_url": base.database_admin_url.replace("change_me_", "real_"),
        }
    )
    app = create_app(prod_cfg)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            assert (await client.get("/web/database/manager")).status_code == 404
            for ep in ("create", "seed-demo", "backup", "drop"):
                res = await client.post(
                    f"/web/database/{ep}",
                    data={"master_password": "ProdMaster#2027", "db_name": "some_db"},
                )
                assert res.status_code == 404, f"{ep} should be disabled in production"

            login_page = await client.get("/auth/login")
            assert login_page.status_code == 200
            assert "/web/database/manager" not in login_page.text

            # Also hidden from Ctrl+K command palette
            slug = f"prod-cmd-{uuid4().hex[:6]}"
            email = f"pcmd-{uuid4().hex[:6]}@demo.local"
            boot = await client.post(
                "/api/v1/auth/bootstrap",
                json={
                    "org_slug": slug,
                    "org_name": "Prod Cmd",
                    "admin_email": email,
                    "admin_name": "Admin",
                    "admin_password": "Password#2027",
                },
            )
            assert boot.status_code == 200
            tok = await client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": "Password#2027", "org_slug": slug},
            )
            cmds = await client.get(
                "/api/v1/workspace/commands",
                headers={"Authorization": f"Bearer {tok.json()['access_token']}"},
            )
            assert cmds.status_code == 200
            assert "/web/database/manager" not in {c["url"] for c in cmds.json()["commands"]}
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_db_manager_routes_full_coverage_create_seed_backup_drop_and_errors(
    migrated_test_db: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert migrated_test_db
    master_plain = "HashedMaster#2027"
    cfg = get_settings().model_copy(
        update={
            "list_db": True,
            "admin_passwd": hash_master_password(master_plain),
        }
    )
    app = create_app(cfg)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            # 1) GET /web/database/manager when list_platform_databases raises -> renders error gracefully
            monkeypatch.setattr(
                db_mgr_routes,
                "list_platform_databases",
                lambda _c: (_ for _ in ()).throw(RuntimeError("pg_down_simulated")),
            )
            err_page = await client.get("/web/database/manager")
            assert err_page.status_code == 200
            assert "pg_down_simulated" in err_page.text

            # Restore list stub for fast route tests
            monkeypatch.setattr(db_mgr_routes, "list_platform_databases", lambda _c: [])

            # 2) POST /web/database/create with with_demo=1 (success + failure)
            monkeypatch.setattr(
                db_mgr_routes,
                "create_platform_database",
                lambda c, *, db_name, root_dir: c.with_database(db_name),
            )

            async def _fake_seed_ok(_cfg: Settings, _db: str) -> tuple[bool, str]:
                return True, "seeded ok"

            async def _fake_seed_fail(_cfg: Settings, _db: str) -> tuple[bool, str]:
                return False, "seed boom"

            monkeypatch.setattr(db_mgr_routes, "_run_cli_seed_demo", _fake_seed_ok)
            res_create_demo = await client.post(
                "/web/database/create",
                data={"master_password": master_plain, "db_name": "demo_created_db", "with_demo": "1"},
            )
            assert res_create_demo.status_code == 200
            assert "demo_created_db" in res_create_demo.text

            monkeypatch.setattr(db_mgr_routes, "_run_cli_seed_demo", _fake_seed_fail)
            res_create_seed_fail = await client.post(
                "/web/database/create",
                data={"master_password": master_plain, "db_name": "demo_fail_db", "with_demo": "1"},
            )
            assert res_create_seed_fail.status_code == 500
            assert "seed boom" in res_create_seed_fail.text

            # 3) POST /web/database/create with with_demo=0 -> bootstraps org via AuthService
            boot_called: list[dict[str, Any]] = []

            class _FakeAuth:
                def __init__(self, _sf: Any, *, cfg: Settings) -> None:
                    self.cfg = cfg

                async def bootstrap_organization(self, **kwargs: Any) -> dict[str, Any]:
                    boot_called.append(kwargs)
                    return {"org_slug": kwargs["org_slug"]}

            monkeypatch.setattr(db_mgr_routes, "AuthService", _FakeAuth)
            res_create_clean = await client.post(
                "/web/database/create",
                data={
                    "master_password": master_plain,
                    "db_name": "clean_org_db",
                    "org_slug": "clean-co",
                    "org_name": "Clean Co",
                    "admin_email": "admin@clean.local",
                    "with_demo": "0",
                },
            )
            assert res_create_clean.status_code == 200
            assert len(boot_called) == 1 and boot_called[0]["org_slug"] == "clean-co"

            # Create error branches: wrong master password (403) + unexpected exception (400)
            res_bad_pw = await client.post(
                "/web/database/create",
                data={"master_password": "wrong", "db_name": "x_db"},
            )
            assert res_bad_pw.status_code == 403

            monkeypatch.setattr(
                db_mgr_routes,
                "create_platform_database",
                lambda c, *, db_name, root_dir: (_ for _ in ()).throw(RuntimeError("disk full")),
            )
            res_create_err = await client.post(
                "/web/database/create",
                data={"master_password": master_plain, "db_name": "x_db"},
            )
            assert res_create_err.status_code == 400
            assert "disk full" in res_create_err.text

            # 4) POST /web/database/seed-demo: success (200), fail (500), wrong pw (403)
            monkeypatch.setattr(db_mgr_routes, "_run_cli_seed_demo", _fake_seed_ok)
            assert (
                await client.post(
                    "/web/database/seed-demo",
                    data={"master_password": master_plain, "db_name": cfg.active_db_name},
                )
            ).status_code == 200

            monkeypatch.setattr(db_mgr_routes, "_run_cli_seed_demo", _fake_seed_fail)
            assert (
                await client.post(
                    "/web/database/seed-demo",
                    data={"master_password": master_plain, "db_name": cfg.active_db_name},
                )
            ).status_code == 500

            assert (
                await client.post(
                    "/web/database/seed-demo",
                    data={"master_password": "bad", "db_name": cfg.active_db_name},
                )
            ).status_code == 403

            # 5) POST /web/database/backup: success (200), AppError (403), generic error (400)
            fake_dump = tmp_path / "test_backup.dump"
            fake_dump.write_bytes(b"PGDMP")
            monkeypatch.setattr(
                db_mgr_routes,
                "backup_platform_database",
                lambda c, *, db_name, output_dir: fake_dump,
            )
            res_bkp = await client.post(
                "/web/database/backup",
                data={"master_password": master_plain, "db_name": cfg.active_db_name},
            )
            assert res_bkp.status_code == 200
            assert "test_backup.dump" in res_bkp.text

            assert (
                await client.post(
                    "/web/database/backup",
                    data={"master_password": "wrong", "db_name": cfg.active_db_name},
                )
            ).status_code == 403

            monkeypatch.setattr(
                db_mgr_routes,
                "backup_platform_database",
                lambda c, *, db_name, output_dir: (_ for _ in ()).throw(RuntimeError("pg_dump error")),
            )
            res_bkp_err = await client.post(
                "/web/database/backup",
                data={"master_password": master_plain, "db_name": cfg.active_db_name},
            )
            assert res_bkp_err.status_code == 400

            # 6) POST /web/database/drop: success (200) & cannot-drop-active AppError (409)
            monkeypatch.setattr(db_mgr_routes, "drop_platform_database", lambda c, *, db_name: None)
            res_drop = await client.post(
                "/web/database/drop",
                data={"master_password": master_plain, "db_name": "standby_db"},
            )
            assert res_drop.status_code == 200
            assert "standby_db" in res_drop.text

            def _cannot_drop_active(c: Settings, *, db_name: str) -> None:
                raise AppError("db.cannot_drop_active", status_code=409)

            monkeypatch.setattr(db_mgr_routes, "drop_platform_database", _cannot_drop_active)
            assert (
                await client.post(
                    "/web/database/drop",
                    data={"master_password": master_plain, "db_name": cfg.active_db_name},
                )
            ).status_code == 409
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_run_cli_seed_demo_helper_and_real_backup_restore_cycle(
    migrated_test_db: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert migrated_test_db
    cfg = get_settings()

    # Cover `_run_cli_seed_demo` helper cleanly with a fake subprocess
    class _FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"seeded cleanly", b""

    async def _fake_exec(*_args: Any, **_kwargs: Any) -> _FakeProc:
        return _FakeProc()

    monkeypatch.setattr(db_mgr_routes.asyncio, "create_subprocess_exec", _fake_exec)
    ok, out = await db_mgr_routes._run_cli_seed_demo(
        cfg.model_copy(update={"config_file": "/tmp/fake.conf"}), cfg.active_db_name
    )
    assert ok is True and "seeded cleanly" in out

    # Real PostgreSQL backup -> restore into temp DB -> ensure_runtime_role_grants -> drop
    ensure_runtime_role_grants(cfg)
    dump_path = backup_platform_database(cfg, db_name=cfg.active_db_name, output_dir=tmp_path)
    assert dump_path.is_file() and dump_path.stat().st_size > 0

    restored_db = f"aifw_rst_{uuid4().hex[:8]}"
    try:
        restore_platform_database(cfg, db_name=restored_db, backup_file=dump_path)
    finally:
        drop_platform_database(cfg, db_name=restored_db)

    # Error branches: dropping active DB & restoring missing file
    with pytest.raises(AppError) as exc_act:
        drop_platform_database(cfg, db_name=cfg.active_db_name)
    assert exc_act.value.code == "db.cannot_drop_active"

    with pytest.raises(AppError) as exc_missing:
        restore_platform_database(cfg, db_name="aifw_missing_file_db", backup_file=tmp_path / "nope.dump")
    assert exc_missing.value.code == "db.backup_file_not_found"
