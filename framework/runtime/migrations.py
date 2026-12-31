from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from alembic.config import Config

from framework.runtime.config import get_settings


def discover_migration_locations(
    root_dir: Path,
    addons_paths: Sequence[Path] | None = None,
) -> list[str]:
    """Return Alembic version_locations covering core plus all per-module branches across addons_path."""
    locations = [str(root_dir / "migrations" / "core" / "versions")]
    seen = set(locations)
    search_roots = list(addons_paths) if addons_paths is not None else get_settings().resolve_addons_paths(root_dir)
    if not search_roots:
        search_roots = [root_dir / "modules"]

    for addons_dir in search_roots:
        if not addons_dir.is_dir():
            continue
        for mod_ver in sorted(addons_dir.glob("*/migrations/versions")):
            ver_str = str(mod_ver)
            if mod_ver.is_dir() and ver_str not in seen:
                seen.add(ver_str)
                locations.append(ver_str)
    return locations


def build_alembic_config(
    root_dir: Path,
    addons_paths: Sequence[Path] | None = None,
) -> Config:
    """Build an Alembic Config with multi-branch version_locations pre-populated for ScriptDirectory."""
    cfg = Config(str(root_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(root_dir / "migrations"))
    cfg.set_main_option(
        "version_locations",
        os.pathsep.join(discover_migration_locations(root_dir, addons_paths=addons_paths)),
    )
    return cfg
