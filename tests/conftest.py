from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest
from alembic import command

from framework.runtime.migrations import build_alembic_config

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_dotenv_defaults(path: Path) -> None:
    """Populate unset TEST_* environment variables from a local gitignored dotenv file."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key.startswith("TEST_") and key not in os.environ and val:
            os.environ[key] = val


_load_dotenv_defaults(_REPO_ROOT / ".env.test")
_load_dotenv_defaults(_REPO_ROOT / ".env")


def _strip_sa_driver(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _extract_db_name(pg_url: str, default: str = "ai_first_platform_test") -> str:
    parsed = urlparse(_strip_sa_driver(pg_url))
    name = parsed.path.lstrip("/")
    return name or default


def _build_test_db_urls() -> tuple[str, str, str, str, str, str]:
    """
    Resolve isolated test DB URLs strictly from environment (CI or local .env.test).
    Never hardcode personal credentials in version-controlled test configuration.
    """
    default_db = os.environ.get("TEST_DB_NAME", "ai_first_platform_test")
    default_role = os.environ.get("TEST_APP_ROLE", "ai_first_app_user")
    default_pass = os.environ.get("TEST_APP_PASS", "ai_first_test_pw")

    owner_url = os.environ.get("TEST_DATABASE_OWNER_URL", "").strip()
    admin_base = os.environ.get("TEST_ADMIN_DB_BASE", "").strip().rstrip("/")
    app_url = os.environ.get("TEST_DATABASE_URL", "").strip()

    if not owner_url:
        base = admin_base or "postgresql://postgres:postgres@127.0.0.1:5432"
        owner_url = f"postgresql+psycopg://{base.removeprefix('postgresql://').removeprefix('postgres://')}/{default_db}"
    if not admin_base:
        parsed_owner = urlparse(_strip_sa_driver(owner_url))
        admin_base = urlunparse(parsed_owner._replace(path="")).rstrip("/")

    db_name = _extract_db_name(owner_url, default=default_db)

    if app_url:
        parsed_app = urlparse(_strip_sa_driver(app_url))
        app_role = parsed_app.username or default_role
        app_pass = parsed_app.password or default_pass
    else:
        parsed_owner = urlparse(_strip_sa_driver(owner_url))
        host = parsed_owner.hostname or "127.0.0.1"
        port = parsed_owner.port or 5432
        app_role = default_role
        app_pass = default_pass
        app_url = f"postgresql+psycopg://{app_role}:{app_pass}@{host}:{port}/{db_name}"

    return db_name, app_role, app_pass, admin_base, owner_url, app_url


TEST_DB_NAME, TEST_APP_ROLE, TEST_APP_PASS, ADMIN_BASE, TEST_OWNER_DB_URL, TEST_APP_DB_URL = (
    _build_test_db_urls()
)

os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = TEST_APP_DB_URL
os.environ["DATABASE_OWNER_URL"] = TEST_OWNER_DB_URL
os.environ["DATABASE_ADMIN_URL"] = TEST_OWNER_DB_URL


def _ensure_test_db_and_nobyassrls_role() -> None:
    """Create isolated test DB and a genuine NOSUPERUSER NOBYPASSRLS runtime role."""
    try:
        with psycopg.connect(f"{ADMIN_BASE}/postgres", autocommit=True) as conn:
            db_exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,)
            ).fetchone()
            if not db_exists:
                conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')

            role_exists = conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (TEST_APP_ROLE,)
            ).fetchone()
            if not role_exists:
                conn.execute(
                    f"CREATE ROLE {TEST_APP_ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS "
                    f"PASSWORD '{TEST_APP_PASS}'"
                )
            else:
                conn.execute(
                    f"ALTER ROLE {TEST_APP_ROLE} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS "
                    f"PASSWORD '{TEST_APP_PASS}'"
                )
    except psycopg.OperationalError as exc:
        raise RuntimeError(
            "Unable to connect to PostgreSQL test admin DB. Configure TEST_DATABASE_OWNER_URL "
            "(or TEST_ADMIN_DB_BASE) in your environment or gitignored .env.test file."
        ) from exc

    with psycopg.connect(_strip_sa_driver(TEST_OWNER_DB_URL), autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")


def _grant_app_role_privileges_and_clean() -> None:
    """Grant minimal DML privileges to NOBYPASSRLS runtime role and truncate all non-alembic tables."""
    owner_raw_url = _strip_sa_driver(TEST_OWNER_DB_URL)
    with psycopg.connect(owner_raw_url, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute(f"GRANT USAGE ON SCHEMA public TO {TEST_APP_ROLE}")
        conn.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {TEST_APP_ROLE}")
        conn.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {TEST_APP_ROLE}")
        conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph_state")
        conn.execute(f"GRANT USAGE, CREATE ON SCHEMA langgraph_state TO {TEST_APP_ROLE}")
        conn.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA langgraph_state TO {TEST_APP_ROLE}"
        )
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            ).fetchall()
        ]
        if tables:
            quoted = ", ".join(f'"{t}"' for t in tables)
            conn.execute(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE")


@pytest.fixture(scope="session")
def migrated_test_db() -> str:
    """
    Ensure isolated PostgreSQL 16 test DB exists, multi-branch Alembic heads (core + modules)
    are applied as owner, and return the NOBYPASSRLS runtime URL.
    """
    _ensure_test_db_and_nobyassrls_role()

    alembic_cfg = build_alembic_config(_REPO_ROOT)
    command.upgrade(alembic_cfg, "heads")

    _grant_app_role_privileges_and_clean()
    return TEST_APP_DB_URL
