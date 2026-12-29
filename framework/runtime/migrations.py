from __future__ import annotations

import os
from pathlib import Path

from alembic.config import Config


def discover_migration_locations(root_dir: Path) -> list[str]:
    """Return Alembic version_locations covering core plus all per-module migration branches."""
    locations = [str(root_dir / "migrations" / "core" / "versions")]
    modules_dir = root_dir / "modules"
    if modules_dir.is_dir():
        for mod_ver in sorted(modules_dir.glob("*/migrations/versions")):
            if mod_ver.is_dir():
                locations.append(str(mod_ver))
    return locations


def build_alembic_config(root_dir: Path) -> Config:
    """Build an Alembic Config with multi-branch version_locations pre-populated for ScriptDirectory."""
    cfg = Config(str(root_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(root_dir / "migrations"))
    cfg.set_main_option("version_locations", os.pathsep.join(discover_migration_locations(root_dir)))
    return cfg
