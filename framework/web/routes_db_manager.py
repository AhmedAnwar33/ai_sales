"""Odoo-style Web Database Manager (`/web/database/manager`) protected by `admin_passwd`."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from framework.kernel.errors import AppError
from framework.runtime.config import Settings
from framework.runtime.db import make_async_engine, make_session_factory
from framework.runtime.db_manager import (
    backup_platform_database,
    create_platform_database,
    drop_platform_database,
    list_platform_databases,
    verify_master_password,
)
from framework.security.service import AuthService

router = APIRouter(tags=["database-manager"])
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _ensure_db_manager_enabled(request: Request) -> Settings:
    cfg: Settings = request.app.state.settings
    if not cfg.is_db_manager_enabled:
        raise AppError("db.manager_disabled", status_code=404)
    return cfg


async def _run_cli_seed_demo(cfg: Settings, db_name: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env["AIFW_DB_NAME"] = db_name
    if cfg.config_file:
        env["AIFW_CONFIG"] = cfg.config_file
    env["DATABASE_URL"] = cfg.with_database(db_name).database_url
    env["DATABASE_OWNER_URL"] = cfg.with_database(db_name).database_owner_url
    env["DATABASE_ADMIN_URL"] = cfg.with_database(db_name).database_admin_url
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "cli.aifw",
        "-d",
        db_name,
        "seed-demo",
        cwd=str(_REPO_ROOT),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    combined = (out.decode("utf-8", errors="replace") + "\n" + err.decode("utf-8", errors="replace")).strip()
    return proc.returncode == 0, combined[-1000:]


async def _render_db_manager(
    request: Request,
    *,
    status_code: int = 200,
    success_message: str = "",
    error_message: str = "",
    next_cli_cmd: str = "",
) -> HTMLResponse:
    cfg: Settings = request.app.state.settings
    templates = request.app.state.templates
    locale = getattr(request.state, "locale", cfg.default_locale)
    try:
        databases = await asyncio.to_thread(list_platform_databases, cfg)
    except Exception as exc:  # noqa: BLE001
        databases = []
        error_message = error_message or str(exc)

    html = templates.render_ui(
        "database_manager.html",
        {
            "locale": locale,
            "dir": getattr(request.state, "dir", "rtl"),
            "active_db": cfg.active_db_name,
            "config_file": cfg.config_file or "(env)",
            "databases": databases,
            "success_message": success_message,
            "error_message": error_message,
            "next_cli_cmd": next_cli_cmd,
            "return_url": "/web/database/manager",
        },
    )
    return HTMLResponse(content=html, status_code=status_code)


@router.get("/web/database/manager", response_class=HTMLResponse)
async def database_manager_page(request: Request) -> HTMLResponse:
    _ensure_db_manager_enabled(request)
    return await _render_db_manager(request)


@router.post("/web/database/create", response_class=HTMLResponse)
async def database_manager_create(
    request: Request,
    master_password: str = Form(default=""),
    db_name: str = Form(default=""),
    org_slug: str = Form(default="demo"),
    org_name: str = Form(default="شركة النيل الذكية للتقنية"),
    admin_email: str = Form(default="admin@demo.local"),
    admin_password: str = Form(default="Admin#2026"),
    with_demo: str = Form(default=""),
) -> HTMLResponse:
    cfg = _ensure_db_manager_enabled(request)
    try:
        verify_master_password(cfg, master_password)
        target_cfg = await asyncio.to_thread(
            create_platform_database, cfg, db_name=db_name, root_dir=_REPO_ROOT
        )
        load_demo = with_demo.strip().lower() in {"1", "true", "on", "yes"}
        if load_demo:
            ok, output = await _run_cli_seed_demo(cfg, target_cfg.active_db_name)
            if not ok:
                return await _render_db_manager(
                    request,
                    status_code=500,
                    error_message=f"Database created, but demo seeding failed: {output}",
                )
        else:
            engine = make_async_engine(cfg=target_cfg)
            try:
                sf = make_session_factory(engine)
                auth = AuthService(sf, cfg=target_cfg)
                await auth.bootstrap_organization(
                    org_slug=org_slug.strip() or "main",
                    org_name=org_name.strip() or "My Company",
                    admin_email=admin_email.strip() or "admin@company.local",
                    admin_name="Administrator",
                    admin_password=admin_password or "Admin#2026",
                    default_locale=cfg.default_locale,
                )
            finally:
                await engine.dispose()

        conf_arg = f"-c {Path(cfg.config_file).name} " if cfg.config_file else ""
        cmd = f".venv/bin/aifw {conf_arg}-d {target_cfg.active_db_name} server"
        return await _render_db_manager(
            request,
            success_message=f"Database '{target_cfg.active_db_name}' created successfully (demo_data={load_demo}).",
            next_cli_cmd=cmd,
        )
    except AppError as exc:
        return await _render_db_manager(request, status_code=exc.status_code, error_message=exc.code)
    except Exception as exc:  # noqa: BLE001
        return await _render_db_manager(request, status_code=400, error_message=str(exc))


@router.post("/web/database/seed-demo", response_class=HTMLResponse)
async def database_manager_seed_demo(
    request: Request,
    master_password: str = Form(default=""),
    db_name: str = Form(default=""),
) -> HTMLResponse:
    cfg = _ensure_db_manager_enabled(request)
    target_db = (db_name or cfg.active_db_name).strip().lower()
    try:
        verify_master_password(cfg, master_password)
        ok, output = await _run_cli_seed_demo(cfg, target_db)
        if not ok:
            return await _render_db_manager(request, status_code=500, error_message=output)
        return await _render_db_manager(
            request,
            success_message=f"Demo data seeded cleanly on database '{target_db}'.",
        )
    except AppError as exc:
        return await _render_db_manager(request, status_code=exc.status_code, error_message=exc.code)


@router.post("/web/database/backup", response_class=HTMLResponse)
async def database_manager_backup(
    request: Request,
    master_password: str = Form(default=""),
    db_name: str = Form(default=""),
) -> HTMLResponse:
    cfg = _ensure_db_manager_enabled(request)
    target_db = (db_name or cfg.active_db_name).strip().lower()
    try:
        verify_master_password(cfg, master_password)
        backup_file = await asyncio.to_thread(
            backup_platform_database, cfg, db_name=target_db, output_dir=_REPO_ROOT / "backups"
        )
        return await _render_db_manager(
            request,
            success_message=f"Backup created for '{target_db}': {backup_file.name}",
            next_cli_cmd=f".venv/bin/aifw db-restore <new_db> -f {backup_file} --master-password <admin_passwd>",
        )
    except AppError as exc:
        return await _render_db_manager(request, status_code=exc.status_code, error_message=exc.code)
    except Exception as exc:  # noqa: BLE001
        return await _render_db_manager(request, status_code=400, error_message=str(exc))


@router.post("/web/database/drop", response_class=HTMLResponse)
async def database_manager_drop(
    request: Request,
    master_password: str = Form(default=""),
    db_name: str = Form(default=""),
) -> HTMLResponse:
    cfg = _ensure_db_manager_enabled(request)
    try:
        verify_master_password(cfg, master_password)
        await asyncio.to_thread(drop_platform_database, cfg, db_name=db_name)
        return await _render_db_manager(
            request,
            success_message=f"Database '{db_name.strip().lower()}' dropped.",
        )
    except AppError as exc:
        return await _render_db_manager(request, status_code=exc.status_code, error_message=exc.code)
