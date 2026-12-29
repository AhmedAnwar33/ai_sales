from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest
from alembic import command

from framework.runtime.migrations import build_alembic_config

TEST_DB_NAME = "ai_first_platform_test"
TEST_APP_ROLE = "ai_first_app_user"
TEST_APP_PASS = "ai_first_test_pw"

ADMIN_BASE = os.environ.get("TEST_ADMIN_DB_BASE", "postgresql://odoo17:ahmed@127.0.0.1:5432")
TEST_OWNER_DB_URL = f"postgresql+psycopg://odoo17:ahmed@127.0.0.1:5432/{TEST_DB_NAME}"
TEST_APP_DB_URL = f"postgresql+psycopg://{TEST_APP_ROLE}:{TEST_APP_PASS}@127.0.0.1:5432/{TEST_DB_NAME}"

os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = TEST_APP_DB_URL
os.environ["DATABASE_OWNER_URL"] = TEST_OWNER_DB_URL
os.environ["DATABASE_ADMIN_URL"] = TEST_OWNER_DB_URL


def _ensure_test_db_and_nobyassrls_role() -> None:
    """Create isolated test DB and a genuine NOSUPERUSER NOBYPASSRLS runtime role."""
    with psycopg.connect(f"{ADMIN_BASE}/postgres", autocommit=True) as conn:
        db_exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,)).fetchone()
        if not db_exists:
            conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')

        role_exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (TEST_APP_ROLE,)).fetchone()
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


def _grant_app_role_privileges_and_clean() -> None:
    """Grant minimal DML privileges to NOBYPASSRLS runtime role and truncate all non-alembic tables."""
    with psycopg.connect(f"{ADMIN_BASE}/{TEST_DB_NAME}", autocommit=True) as conn:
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

    root = Path(__file__).resolve().parents[1]
    alembic_cfg = build_alembic_config(root)
    command.upgrade(alembic_cfg, "heads")

    _grant_app_role_privileges_and_clean()
    return TEST_APP_DB_URL
