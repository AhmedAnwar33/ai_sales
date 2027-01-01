"""Odoo-style Module Lifecycle Manager (`install` / `upgrade` / `uninstall`) backed by `core_module_states`."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alembic import command as alembic_command
from alembic.script import ScriptDirectory
from sqlalchemy import DateTime, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.loader import LoadedModule, discover_manifests
from framework.kernel.manifest import ModuleManifest
from framework.runtime.config import Settings
from framework.runtime.crud import ModelRegistry
from framework.runtime.db import CoreBase, tenant_transaction, unscoped_transaction
from framework.runtime.db_manager import ensure_runtime_role_grants
from framework.runtime.extensions import ModelExtensionRegistry, purge_module_extension_records
from framework.runtime.migrations import build_alembic_config
from framework.runtime.module_data import ExternalDataService


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class InstalledModuleState(CoreBase):
    """Database-wide registry of discovered/installed/uninstalled modules (global table)."""

    __tablename__ = "core_module_states"

    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="0.1.0")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="uninstalled")
    depends_json: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    installed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now, onupdate=_utc_now)


def _discover_all_manifests(addons_paths: Sequence[Path]) -> dict[str, tuple[Path, ModuleManifest]]:
    """Discover EVERY module manifest on disk regardless of `enabled_by_default`."""
    all_names: set[str] = set()
    for root in addons_paths:
        if not root.is_dir():
            continue
        for toml_path in root.glob("*/module.toml"):
            all_names.add(toml_path.parent.name.strip().lower())
    # Pass all folder names as enabled_modules so disabled-by-default modules are also visible
    discovered = discover_manifests(addons_paths, enabled_modules=all_names)
    # Also ensure manifests whose internal `name` differs from directory name are captured
    return discovered


def _run_module_alembic_branch(
    *,
    root_dir: Path,
    addons_paths: Sequence[Path],
    cfg: Settings,
    module_name: str,
    direction: str,
) -> bool:
    """Upgrade (`head`) or downgrade (`base`) a module's Alembic branch if one exists."""
    alembic_cfg = build_alembic_config(root_dir, addons_paths=list(addons_paths))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    has_branch = any(module_name in (rev.branch_labels or ()) for rev in script_dir.walk_revisions())
    if not has_branch:
        return False
    if direction == "upgrade":
        alembic_command.upgrade(alembic_cfg, f"{module_name}@head")
        ensure_runtime_role_grants(cfg)
    else:
        alembic_command.downgrade(alembic_cfg, f"{module_name}@base")
    return True


class ModuleLifecycleService:
    """Manages module `install`, `upgrade`, `uninstall`, dependency checks, hooks & data purge."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory
        self._ext_data = ExternalDataService(session_factory)

    async def sync_loaded_modules(self, loaded_modules: Sequence[LoadedModule]) -> None:
        """Idempotently record currently booted modules as `installed` if not yet tracked in DB."""
        now = _utc_now()
        async with unscoped_transaction(self._sf) as session:
            existing = {
                row.name: row
                for row in (await session.execute(select(InstalledModuleState))).scalars().all()
            }
            for mod in loaded_modules:
                row = existing.get(mod.name)
                if row is None:
                    session.add(
                        InstalledModuleState(
                            name=mod.name,
                            version=mod.manifest.version,
                            state="installed",
                            depends_json=list(mod.manifest.depends),
                            installed_at=now,
                            updated_at=now,
                        )
                    )

    async def list_modules(
        self,
        addons_paths: Sequence[Path],
        *,
        loaded_names: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        discovered = _discover_all_manifests(addons_paths)
        async with unscoped_transaction(self._sf) as session:
            db_rows = {
                r.name: r for r in (await session.execute(select(InstalledModuleState))).scalars().all()
            }

        items: list[dict[str, Any]] = []
        active_set = loaded_names or set()
        for name in sorted(set(discovered.keys()) | set(db_rows.keys())):
            pair = discovered.get(name)
            row = db_rows.get(name)
            manifest = pair[1] if pair else None
            mod_dir = pair[0] if pair else None
            state = row.state if row is not None else ("installed" if name in active_set else "uninstalled")
            items.append(
                {
                    "name": name,
                    "version": (manifest.version if manifest else (row.version if row else "—")),
                    "state": state,
                    "depends": list(manifest.depends) if manifest else list((row.depends_json if row else []) or []),
                    "permissions": list(manifest.permissions) if manifest else [],
                    "actions_count": len(manifest.actions) if manifest else 0,
                    "has_migrations": bool(mod_dir and (mod_dir / "migrations" / "versions").is_dir()),
                    "has_seed_data": bool(mod_dir and (mod_dir / "data" / "seed.json").is_file()),
                    "root_dir": str(mod_dir) if mod_dir else "",
                }
            )
        return items

    async def install_module(
        self,
        module_name: str,
        *,
        root_dir: Path,
        addons_paths: Sequence[Path],
        cfg: Settings,
        model_registry: ModelRegistry | None = None,
        ctx: OrgContext | None = None,
        with_demo: bool = False,
        run_migrations: bool = True,
        plugin: Any = None,
    ) -> dict[str, Any]:
        key = module_name.strip().lower()
        discovered = _discover_all_manifests(addons_paths)
        if key not in discovered:
            raise AppError("module.not_found", status_code=404, params={"module": key})
        mod_dir, manifest = discovered[key]

        # Install missing dependencies first (DAG order)
        async with unscoped_transaction(self._sf) as session:
            installed_set = {
                r.name
                for r in (
                    await session.execute(
                        select(InstalledModuleState).where(InstalledModuleState.state == "installed")
                    )
                )
                .scalars()
                .all()
            }
        for dep in manifest.depends:
            dep_key = dep.strip().lower()
            if dep_key not in installed_set:
                await self.install_module(
                    dep_key,
                    root_dir=root_dir,
                    addons_paths=addons_paths,
                    cfg=cfg,
                    model_registry=model_registry,
                    ctx=ctx,
                    with_demo=with_demo,
                    run_migrations=run_migrations,
                )

        if plugin is not None and hasattr(plugin, "pre_install"):
            plugin.pre_install()

        migrated = False
        if run_migrations:
            migrated = await asyncio.to_thread(
                _run_module_alembic_branch,
                root_dir=root_dir,
                addons_paths=addons_paths,
                cfg=cfg,
                module_name=key,
                direction="upgrade",
            )

        data_stats = {"created": 0, "updated": 0, "skipped_noupdate": 0, "skipped_demo": 0}
        if ctx is not None and model_registry is not None:
            data_stats = await self._ext_data.load_module_data_files(
                ctx,
                module_name=key,
                module_dir=mod_dir,
                model_registry=model_registry,
                include_demo=with_demo,
            )

        now = _utc_now()
        async with unscoped_transaction(self._sf) as session:
            row = (
                await session.execute(select(InstalledModuleState).where(InstalledModuleState.name == key))
            ).scalar_one_or_none()
            if row is None:
                session.add(
                    InstalledModuleState(
                        name=key,
                        version=manifest.version,
                        state="installed",
                        depends_json=list(manifest.depends),
                        installed_at=now,
                        updated_at=now,
                    )
                )
            else:
                row.version = manifest.version
                row.state = "installed"
                row.depends_json = list(manifest.depends)
                row.installed_at = row.installed_at or now
                row.updated_at = now

        if plugin is not None and hasattr(plugin, "post_install"):
            plugin.post_install()

        return {
            "module": key,
            "version": manifest.version,
            "state": "installed",
            "migrated": migrated,
            "data": data_stats,
        }

    async def upgrade_module(
        self,
        module_name: str,
        *,
        root_dir: Path,
        addons_paths: Sequence[Path],
        cfg: Settings,
        model_registry: ModelRegistry | None = None,
        ctx: OrgContext | None = None,
        with_demo: bool = False,
        run_migrations: bool = True,
        plugin: Any = None,
    ) -> dict[str, Any]:
        key = module_name.strip().lower()
        discovered = _discover_all_manifests(addons_paths)
        if key not in discovered:
            raise AppError("module.not_found", status_code=404, params={"module": key})
        mod_dir, manifest = discovered[key]

        async with unscoped_transaction(self._sf) as session:
            row = (
                await session.execute(select(InstalledModuleState).where(InstalledModuleState.name == key))
            ).scalar_one_or_none()
            if row is None or row.state != "installed":
                raise AppError("module.not_installed", status_code=409, params={"module": key})

        if plugin is not None and hasattr(plugin, "pre_migrate"):
            plugin.pre_migrate()

        migrated = False
        if run_migrations:
            migrated = await asyncio.to_thread(
                _run_module_alembic_branch,
                root_dir=root_dir,
                addons_paths=addons_paths,
                cfg=cfg,
                module_name=key,
                direction="upgrade",
            )

        data_stats = {"created": 0, "updated": 0, "skipped_noupdate": 0, "skipped_demo": 0}
        if ctx is not None and model_registry is not None:
            data_stats = await self._ext_data.load_module_data_files(
                ctx,
                module_name=key,
                module_dir=mod_dir,
                model_registry=model_registry,
                include_demo=with_demo,
            )

        async with unscoped_transaction(self._sf) as session:
            row2 = (
                await session.execute(select(InstalledModuleState).where(InstalledModuleState.name == key))
            ).scalar_one()
            row2.version = manifest.version
            row2.depends_json = list(manifest.depends)
            row2.updated_at = _utc_now()

        if plugin is not None and hasattr(plugin, "post_migrate"):
            plugin.post_migrate()

        return {
            "module": key,
            "version": manifest.version,
            "state": "installed",
            "upgraded": True,
            "migrated": migrated,
            "data": data_stats,
        }

    async def uninstall_module(
        self,
        module_name: str,
        *,
        root_dir: Path,
        addons_paths: Sequence[Path],
        cfg: Settings,
        model_registry: ModelRegistry | None = None,
        extension_registry: ModelExtensionRegistry | None = None,
        ctx: OrgContext | None = None,
        purge_data: bool = True,
        downgrade_schema: bool = False,
        plugin: Any = None,
    ) -> dict[str, Any]:
        key = module_name.strip().lower()
        discovered = _discover_all_manifests(addons_paths)

        async with unscoped_transaction(self._sf) as session:
            all_installed = list(
                (
                    await session.execute(
                        select(InstalledModuleState).where(InstalledModuleState.state == "installed")
                    )
                )
                .scalars()
                .all()
            )
            target_row = next((r for r in all_installed if r.name == key), None)
            if target_row is None:
                raise AppError("module.not_installed", status_code=409, params={"module": key})

            # Dependency safety guard: refuse uninstall if another installed module depends on `key`
            dependents: list[str] = []
            for other in all_installed:
                if other.name == key:
                    continue
                deps = set(other.depends_json or [])
                if other.name in discovered:
                    deps.update(d.strip().lower() for d in discovered[other.name][1].depends)
                if key in deps:
                    dependents.append(other.name)
            if dependents:
                raise AppError(
                    "module.has_installed_dependents",
                    status_code=409,
                    params={"module": key, "dependents": sorted(dependents)},
                )

        if plugin is not None and hasattr(plugin, "pre_uninstall"):
            plugin.pre_uninstall()

        purge_stats: dict[str, int] = {"unlinked_records": 0, "removed_external_ids": 0, "removed_extensions": 0}
        if purge_data and ctx is not None:
            if model_registry is not None:
                ext_res = await self._ext_data.purge_module_data(
                    ctx, module=key, model_registry=model_registry
                )
                purge_stats.update(ext_res)
            async with tenant_transaction(ctx.org_id, self._sf) as session:
                purge_stats["removed_extensions"] = await purge_module_extension_records(
                    session, module_name=key
                )

        if extension_registry is not None:
            extension_registry.unregister_module(key)

        downgraded = False
        if downgrade_schema:
            downgraded = await asyncio.to_thread(
                _run_module_alembic_branch,
                root_dir=root_dir,
                addons_paths=addons_paths,
                cfg=cfg,
                module_name=key,
                direction="downgrade",
            )

        async with unscoped_transaction(self._sf) as session:
            row = (
                await session.execute(select(InstalledModuleState).where(InstalledModuleState.name == key))
            ).scalar_one()
            row.state = "uninstalled"
            row.updated_at = _utc_now()

        return {
            "module": key,
            "state": "uninstalled",
            "downgraded_schema": downgraded,
            "purge": purge_stats,
        }


__all__ = [
    "InstalledModuleState",
    "ModuleLifecycleService",
]
