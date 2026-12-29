from __future__ import annotations

import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

from framework.ai import models as _ai_models  # noqa: F401
from framework.runtime.config import get_settings
from framework.runtime.db import CoreBase
from framework.security import models as _security_models  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Auto-discover per-module migration branches under modules/*/migrations/versions
ROOT_DIR = Path(__file__).resolve().parent.parent
locations = [str(ROOT_DIR / "migrations" / "core" / "versions")]
modules_dir = ROOT_DIR / "modules"
if modules_dir.is_dir():
    for mod_ver in sorted(modules_dir.glob("*/migrations/versions")):
        if mod_ver.is_dir():
            locations.append(str(mod_ver))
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
