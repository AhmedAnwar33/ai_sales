"""Odoo-style single-database management service (`db-list`, `db-create`, `db-drop`).

Runs strictly in `framework.runtime` (zero upward imports) using `database_owner_url`
for DDL/maintenance and preserving 3-role `NOBYPASSRLS` grants on every new database.
"""

from __future__ import annotations

import hmac
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import psycopg
from alembic import command as alembic_command
from psycopg import sql
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from framework.kernel.errors import AppError
from framework.runtime.config import Settings, replace_url_db_name
from framework.runtime.migrations import build_alembic_config

_VALID_DB_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,50}$")
_RESERVED_DBS = frozenset({"postgres", "template0", "template1"})
_PLACEHOLDER_MASTER_PASSWORDS = frozenset({"", "change_me_super_admin_password"})
_MASTER_PASSWORD_HASHER = PasswordHash((Argon2Hasher(),))


def is_master_password_hashed(stored: str) -> bool:
    """Return True if `admin_passwd` is stored as an Argon2id PHC hash string."""
    return (stored or "").strip().startswith("$argon2")


def hash_master_password(plain_password: str) -> str:
    """Hash a master `admin_passwd` using Argon2id for safe storage in `aifw.conf` / env."""
    cleaned = (plain_password or "").strip()
    if len(cleaned) < 8:
        raise AppError("db.master_password_too_short", status_code=422)
    return _MASTER_PASSWORD_HASHER.hash(cleaned)


def validate_db_name(db_name: str) -> str:
    cleaned = (db_name or "").strip().lower()
    if not _VALID_DB_NAME_RE.match(cleaned) or cleaned in _RESERVED_DBS:
        raise AppError(
            "db.invalid_name",
            status_code=422,
            params={"db_name": db_name},
        )
    return cleaned


def verify_master_password(cfg: Settings, supplied: str) -> None:
    expected = (cfg.admin_passwd or "").strip()
    candidate = (supplied or "").strip()
    if not expected or (cfg.is_strict_env and expected in _PLACEHOLDER_MASTER_PASSWORDS):
        raise AppError("db.master_password_not_configured", status_code=403)
    if not candidate:
        raise AppError("db.master_password_invalid", status_code=403)
    if is_master_password_hashed(expected):
        try:
            ok = _MASTER_PASSWORD_HASHER.verify(candidate, expected)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            raise AppError("db.master_password_invalid", status_code=403)
        return
    if cfg.is_strict_env:
        raise AppError("db.master_password_not_hashed", status_code=403)
    if not hmac.compare_digest(expected, candidate):
        raise AppError("db.master_password_invalid", status_code=403)


def _to_psycopg_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _url_username(url: str) -> str:
    return unquote(urlparse(_to_psycopg_url(url)).username or "")


def _inspect_single_platform_db(owner_url: str, db_name: str, *, active_db: str) -> dict[str, Any] | None:
    target_url = _to_psycopg_url(replace_url_db_name(owner_url, db_name))
    try:
        with psycopg.connect(target_url, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT to_regclass('public.organizations'), to_regclass('public.alembic_version'), "
                    "to_regclass('public.core_scheduled_jobs')"
                )
                has_orgs, has_alembic, has_jobs = cur.fetchone() or (None, None, None)
                if not has_orgs or not has_alembic or not has_jobs:
                    return None
                cur.execute("SELECT count(*) FROM organizations")
                orgs_count = int((cur.fetchone() or (0,))[0])
                cur.execute("SELECT count(*) FROM users")
                users_count = int((cur.fetchone() or (0,))[0])
                leads_count = 0
                cur.execute("SELECT to_regclass('public.mod_ai_sales_leads')")
                if (cur.fetchone() or (None,))[0]:
                    cur.execute("SELECT count(*) FROM mod_ai_sales_leads")
                    leads_count = int((cur.fetchone() or (0,))[0])
                return {
                    "name": db_name,
                    "is_active": db_name == active_db,
                    "organizations_count": orgs_count,
                    "users_count": users_count,
                    "leads_count": leads_count,
                }
    except Exception:  # noqa: BLE001
        return None


def list_platform_databases(cfg: Settings) -> list[dict[str, Any]]:
    """List PostgreSQL databases belonging to AI-First Platform (excluding unrelated DBs)."""
    active_db = cfg.active_db_name
    maint_url = _to_psycopg_url(replace_url_db_name(cfg.database_owner_url, "postgres"))
    with psycopg.connect(maint_url, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT datname FROM pg_database WHERE datistemplate = false AND datname <> 'postgres' ORDER BY datname"
            )
            all_names = [str(r[0]) for r in cur.fetchall()]

    # Always inspect active_db first plus platform-named candidates; skip unrelated Odoo DBs efficiently
    platform_dbs: list[dict[str, Any]] = []
    for name in all_names:
        info = _inspect_single_platform_db(cfg.database_owner_url, name, active_db=active_db)
        if info is not None:
            platform_dbs.append(info)
    platform_dbs.sort(key=lambda item: (not item["is_active"], item["name"]))
    return platform_dbs


def _grant_runtime_role_privileges(conn: psycopg.Connection[Any], runtime_role: str) -> None:
    if not runtime_role:
        return
    role_id = sql.Identifier(runtime_role)
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (runtime_role,))
        if cur.fetchone() is None:
            return
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role_id))
        cur.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA langgraph_state TO {}").format(role_id))
        cur.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(role_id))
        cur.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(role_id))
        cur.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}").format(
                role_id
            )
        )
        cur.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {}").format(role_id)
        )


def ensure_runtime_role_grants(cfg: Settings) -> None:
    """Idempotently grant runtime NOBYPASSRLS role privileges on all public tables & sequences."""
    runtime_role = _url_username(cfg.database_url)
    owner_role = _url_username(cfg.database_owner_url)
    if not runtime_role or runtime_role == owner_role:
        return
    owner_url = _to_psycopg_url(cfg.database_owner_url)
    with psycopg.connect(owner_url, autocommit=True, connect_timeout=5) as conn:
        _grant_runtime_role_privileges(conn, runtime_role)


def create_platform_database(
    cfg: Settings,
    *,
    db_name: str,
    root_dir: Path,
) -> Settings:
    """Create a fresh PostgreSQL 16 DB, install pgvector, grant NOBYPASSRLS role, and upgrade Alembic heads."""
    clean_name = validate_db_name(db_name)
    owner_role = _url_username(cfg.database_owner_url)
    runtime_role = _url_username(cfg.database_url)
    maint_url = _to_psycopg_url(replace_url_db_name(cfg.database_owner_url, "postgres"))

    with psycopg.connect(maint_url, autocommit=True, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (clean_name,))
            if cur.fetchone() is not None:
                raise AppError("db.already_exists", status_code=409, params={"db_name": clean_name})
            if owner_role:
                cur.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(clean_name), sql.Identifier(owner_role)
                    )
                )
            else:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(clean_name)))

    target_cfg = cfg.with_database(clean_name)
    target_owner_url = _to_psycopg_url(target_cfg.database_owner_url)
    with psycopg.connect(target_owner_url, autocommit=True, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute("CREATE SCHEMA IF NOT EXISTS langgraph_state")
        _grant_runtime_role_privileges(conn, runtime_role)

    prev_owner = os.environ.get("DATABASE_OWNER_URL")
    prev_db = os.environ.get("AIFW_DB_NAME")
    os.environ["DATABASE_OWNER_URL"] = target_cfg.database_owner_url
    os.environ["AIFW_DB_NAME"] = clean_name
    try:
        alembic_cfg = build_alembic_config(root_dir, addons_paths=target_cfg.resolve_addons_paths(root_dir))
        alembic_command.upgrade(alembic_cfg, "heads")
    finally:
        if prev_owner is None:
            os.environ.pop("DATABASE_OWNER_URL", None)
        else:
            os.environ["DATABASE_OWNER_URL"] = prev_owner
        if prev_db is None:
            os.environ.pop("AIFW_DB_NAME", None)
        else:
            os.environ["AIFW_DB_NAME"] = prev_db

    # Re-apply grants on newly created Alembic tables for runtime NOBYPASSRLS role
    with psycopg.connect(target_owner_url, autocommit=True, connect_timeout=5) as conn:
        _grant_runtime_role_privileges(conn, runtime_role)

    return target_cfg


def drop_platform_database(cfg: Settings, *, db_name: str) -> None:
    """Safely terminate connections and drop a non-active PostgreSQL database."""
    clean_name = validate_db_name(db_name)
    if clean_name == cfg.active_db_name:
        raise AppError("db.cannot_drop_active", status_code=409, params={"db_name": clean_name})

    maint_url = _to_psycopg_url(replace_url_db_name(cfg.database_owner_url, "postgres"))
    with psycopg.connect(maint_url, autocommit=True, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (clean_name,))
            if cur.fetchone() is None:
                raise AppError("db.not_found", status_code=404, params={"db_name": clean_name})
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (clean_name,),
            )
            cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(clean_name)))


def _pg_cli_env_and_args(owner_url: str, db_name: str) -> tuple[dict[str, str], list[str]]:
    parsed = urlparse(_to_psycopg_url(owner_url))
    env = dict(os.environ)
    if parsed.password:
        env["PGPASSWORD"] = unquote(parsed.password)
    args = [
        "-h",
        parsed.hostname or "127.0.0.1",
        "-p",
        str(parsed.port or 5432),
        "-U",
        unquote(parsed.username or "postgres"),
        "-d",
        db_name,
    ]
    return env, args


def backup_platform_database(cfg: Settings, *, db_name: str | None = None, output_dir: Path) -> Path:
    """Create a PostgreSQL custom-format backup dump (`.dump`) without exposing passwords on argv."""
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise AppError("db.pg_dump_not_found", status_code=500)
    clean_name = validate_db_name(db_name or cfg.active_db_name)
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    out_file = (output_dir / f"{clean_name}_{ts}.dump").resolve()
    env, conn_args = _pg_cli_env_and_args(cfg.database_owner_url, clean_name)
    res = subprocess.run(
        [pg_dump, "--format=custom", "--no-owner", "--file", str(out_file), *conn_args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise AppError("db.backup_failed", status_code=500, params={"detail": res.stderr.strip()[:400]})
    return out_file


def restore_platform_database(
    cfg: Settings,
    *,
    db_name: str,
    backup_file: Path,
) -> None:
    """Restore a `.dump` backup into a new PostgreSQL database (creates DB + pgvector + runtime grants)."""
    pg_restore = shutil.which("pg_restore")
    if not pg_restore:
        raise AppError("db.pg_restore_not_found", status_code=500)
    if not backup_file.is_file():
        raise AppError("db.backup_file_not_found", status_code=404, params={"file": str(backup_file)})

    clean_name = validate_db_name(db_name)
    owner_role = _url_username(cfg.database_owner_url)
    runtime_role = _url_username(cfg.database_url)
    maint_url = _to_psycopg_url(replace_url_db_name(cfg.database_owner_url, "postgres"))
    with psycopg.connect(maint_url, autocommit=True, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (clean_name,))
            if cur.fetchone() is None:
                if owner_role:
                    cur.execute(
                        sql.SQL("CREATE DATABASE {} OWNER {}").format(
                            sql.Identifier(clean_name), sql.Identifier(owner_role)
                        )
                    )
                else:
                    cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(clean_name)))

    target_owner_url = _to_psycopg_url(replace_url_db_name(cfg.database_owner_url, clean_name))
    with psycopg.connect(target_owner_url, autocommit=True, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute("CREATE SCHEMA IF NOT EXISTS langgraph_state")

    env, conn_args = _pg_cli_env_and_args(cfg.database_owner_url, clean_name)
    res = subprocess.run(
        [pg_restore, "--no-owner", "--clean", "--if-exists", *conn_args, str(backup_file)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode not in (0, 1):  # pg_restore returns 1 for non-fatal warnings on --if-exists
        raise AppError("db.restore_failed", status_code=500, params={"detail": res.stderr.strip()[:400]})

    with psycopg.connect(target_owner_url, autocommit=True, connect_timeout=5) as conn:
        _grant_runtime_role_privileges(conn, runtime_role)
