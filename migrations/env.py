from __future__ import annotations

import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

from framework.ai import models as _ai_models  # noqa: F401
from framework.runtime.config import get_settings
from framework.runtime.db import CoreBase
from framework.runtime.migrations import discover_migration_locations
from framework.security import models as _security_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Auto-discover per-module migration branches across all configured addons_path directories
ROOT_DIR = Path(__file__).resolve().parent.parent
_settings = get_settings()
locations = discover_migration_locations(ROOT_DIR, addons_paths=_settings.resolve_addons_paths(ROOT_DIR))
config.set_main_option("version_locations", os.pathsep.join(locations))

target_metadata = CoreBase.metadata


def _owner_sync_url() -> str:
    raw = os.environ.get("DATABASE_OWNER_URL") or get_settings().database_owner_url
    return raw


def run_migrations_offline() -> None:
    context.configure(
        url=_owner_sync_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _owner_sync_url()
    connectable = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
