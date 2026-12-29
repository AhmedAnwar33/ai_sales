from __future__ import annotations

import os
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config

TEST_DB_NAME = "ai_first_platform_test"
ADMIN_BASE = os.environ.get("TEST_ADMIN_DB_BASE", "postgresql://odoo17:ahmed@127.0.0.1:5432")
TEST_DB_URL = f"postgresql+psycopg://odoo17:ahmed@127.0.0.1:5432/{TEST_DB_NAME}"

os.environ["APP_ENV"] = "test"
os.environ.setdefault("DATABASE_URL", TEST_DB_URL)
os.environ.setdefault("DATABASE_OWNER_URL", TEST_DB_URL)
os.environ.setdefault("DATABASE_ADMIN_URL", TEST_DB_URL)


@pytest.fixture(scope="session")
def migrated_test_db() -> str:
    """Ensure isolated PostgreSQL 16 test database exists and Alembic heads are applied cleanly."""
    with psycopg.connect(f"{ADMIN_BASE}/postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')

    root = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(alembic_cfg, "heads")
    return TEST_DB_URL
