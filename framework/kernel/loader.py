from __future__ import annotations

import importlib.util
import sys
import tomllib
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pluggy

from framework.kernel.errors import AppError
from framework.kernel.hooks import HOOK_NAMESPACE, PlatformHookSpec
from framework.kernel.manifest import ActionRegistry, ModuleManifest
from framework.kernel.registry import ProviderRegistry


@dataclass(slots=True)
class LoadedModule:
    name: str
    manifest: ModuleManifest
    root_dir: Path
    plugin: Any
    locales_dir: Path | None = None
    templates_dir: Path | None = None
    prompts_dir: Path | None = None
    migrations_dir: Path | None = None


def discover_manifests(
    modules_root: Path,
    *,
    disabled_modules: set[str] | None = None,
    enabled_modules: set[str] | None = None,
) -> dict[str, tuple[Path, ModuleManifest]]:
    """Scan modules/*/module.toml and return active validated manifests."""
    disabled = {m.strip().lower() for m in (disabled_modules or set()) if m.strip()}
    forced_enabled = {m.strip().lower() for m in (enabled_modules or set()) if m.strip()}
    discovered: dict[str, tuple[Path, ModuleManifest]] = {}

    if not modules_root.is_dir():
        return discovered

    for toml_path in sorted(modules_root.glob("*/module.toml")):
        with toml_path.open("rb") as fh:
            raw = tomllib.load(fh)
        manifest = ModuleManifest.model_validate(raw)
        key = manifest.name.strip().lower()
        if key in disabled:
            continue
        if not manifest.enabled_by_default and key not in forced_enabled:
            continue
        if key in discovered:
            raise AppError("module.duplicate_name", status_code=500, params={"module": key})
        discovered[key] = (toml_path.parent, manifest)
    return discovered


def resolve_dependency_order(manifests: dict[str, ModuleManifest]) -> list[str]:
    """Topologically sort modules by `depends`, failing fast on missing or cyclic dependencies."""
    in_degree: dict[str, int] = {name: 0 for name in manifests}
    dependents: dict[str, list[str]] = {name: [] for name in manifests}

    for name, manifest in manifests.items():
        for dep in manifest.depends:
            dep_key = dep.strip().lower()
            if dep_key not in manifests:
                raise AppError(
                    "module.missing_dependency",
                    status_code=500,
                    params={"module": name, "dependency": dep_key},
                )
            dependents[dep_key].append(name)
            in_degree[name] += 1

    queue: deque[str] = deque(sorted(n for n, deg in in_degree.items() if deg == 0))
    ordered: list[str] = []
    while queue:
        current = queue.popleft()
        ordered.append(current)
        for nxt in sorted(dependents[current]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(ordered) != len(manifests):
        remaining = sorted(set(manifests.keys()) - set(ordered))
        raise AppError(
            "module.dependency_cycle",
            status_code=500,
            params={"modules": remaining},
        )
    return ordered


def _load_plugin_instance(module_name: str, module_dir: Path) -> Any:
    plugin_file = module_dir / "plugin.py"
    if not plugin_file.is_file():
        return None
    full_mod_name = f"_aifw_module_{module_name}_plugin"
    spec = importlib.util.spec_from_file_location(full_mod_name, str(plugin_file))
    if spec is None or spec.loader is None:
        raise AppError("module.plugin_load_failed", status_code=500, params={"module": module_name})
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_mod_name] = mod
    spec.loader.exec_module(mod)
    if hasattr(mod, "create_plugin"):
        return mod.create_plugin()
    if hasattr(mod, "plugin"):
        return mod.plugin
    return mod


class ModuleLoader:
    """Pure pluggy-based module loader with DAG dependency resolution and zero static module imports."""

    def __init__(self) -> None:
        self.pm = pluggy.PluginManager(HOOK_NAMESPACE)
        self.pm.add_hookspecs(PlatformHookSpec)
        self._loaded: list[LoadedModule] = []

    def load_all(
        self,
        modules_root: Path,
        *,
        disabled_modules: set[str] | None = None,
        enabled_modules: set[str] | None = None,
    ) -> list[LoadedModule]:
        discovered = discover_manifests(
            modules_root,
            disabled_modules=disabled_modules,
            enabled_modules=enabled_modules,
        )
        manifest_map = {name: pair[1] for name, pair in discovered.items()}
        order = resolve_dependency_order(manifest_map)

        self._loaded.clear()
        for name in order:
            mod_dir, manifest = discovered[name]
            plugin = _load_plugin_instance(name, mod_dir)
            if plugin is not None:
                self.pm.register(plugin, name=name)
            loaded = LoadedModule(
                name=name,
                manifest=manifest,
                root_dir=mod_dir,
                plugin=plugin,
                locales_dir=mod_dir / "locales" if (mod_dir / "locales").is_dir() else None,
                templates_dir=mod_dir / "templates" if (mod_dir / "templates").is_dir() else None,
                prompts_dir=mod_dir / "prompts" if (mod_dir / "prompts").is_dir() else None,
                migrations_dir=(
                    mod_dir / "migrations" / "versions"
                    if (mod_dir / "migrations" / "versions").is_dir()
                    else None
                ),
            )
            self._loaded.append(loaded)
        return list(self._loaded)

    def loaded_modules(self) -> list[LoadedModule]:
        return list(self._loaded)

    def register_actions(self, action_registry: ActionRegistry) -> None:
        for mod in self._loaded:
            for action in mod.manifest.actions:
                if action_registry.resolve_path(action.resolved_path) is None:
                    action_registry.register(action)
        self.pm.hook.register_actions(registry=action_registry)

    def register_providers(self, provider_registry: ProviderRegistry) -> None:
        self.pm.hook.register_providers(registry=provider_registry)

    def register_routes(self, app: Any) -> None:
        self.pm.hook.register_routes(app=app)

    def register_action_handlers(self, handlers: dict[str, Any]) -> None:
        self.pm.hook.register_action_handlers(handlers=handlers)
