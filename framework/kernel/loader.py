from __future__ import annotations

import importlib.util
import sys
import tomllib
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pluggy

from framework.kernel.errors import AppError
from framework.kernel.hooks import HOOK_NAMESPACE, PlatformHookSpec
from framework.kernel.manifest import ActionRegistry, ModuleManifest
from framework.kernel.menus import MenuRegistry
from framework.kernel.registry import ProviderRegistry
from framework.kernel.views import ViewRegistry, WidgetRegistry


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
    modules_root: Path | Sequence[Path],
    *,
    disabled_modules: set[str] | None = None,
    enabled_modules: set[str] | None = None,
) -> dict[str, tuple[Path, ModuleManifest]]:
    """Scan one or more addons directories (`*/module.toml`) and return active validated manifests."""
    disabled = {m.strip().lower() for m in (disabled_modules or set()) if m.strip()}
    forced_enabled = {m.strip().lower() for m in (enabled_modules or set()) if m.strip()}
    discovered: dict[str, tuple[Path, ModuleManifest]] = {}

    roots = [modules_root] if isinstance(modules_root, Path) else list(modules_root)
    for root in roots:
        if not root.is_dir():
            continue
        for toml_path in sorted(root.glob("*/module.toml")):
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
    pkg_name = f"_aifw_module_{module_name}"
    if pkg_name not in sys.modules:
        pkg_spec = importlib.util.spec_from_file_location(
            pkg_name,
            str(module_dir / "__init__.py"),
            submodule_search_locations=[str(module_dir)],
        )
        if pkg_spec is not None and pkg_spec.loader is not None:
            pkg_mod = importlib.util.module_from_spec(pkg_spec)
            sys.modules[pkg_name] = pkg_mod
            if (module_dir / "__init__.py").is_file():
                pkg_spec.loader.exec_module(pkg_mod)
    full_mod_name = f"{pkg_name}.plugin"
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
        modules_root: Path | Sequence[Path],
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

    def register_menus(self, menu_registry: MenuRegistry) -> None:
        for mod in self._loaded:
            if mod.plugin is not None and hasattr(mod.plugin, "register_menus"):
                mod.plugin.register_menus(registry=menu_registry)

    def register_providers(self, provider_registry: ProviderRegistry) -> None:
        self.pm.hook.register_providers(registry=provider_registry)

    def register_routes(self, app: Any) -> None:
        self.pm.hook.register_routes(app=app)

    def register_action_handlers(self, handlers: dict[str, Any]) -> None:
        self.pm.hook.register_action_handlers(handlers=handlers)

    def register_widgets(self, widget_registry: WidgetRegistry) -> None:
        for mod in self._loaded:
            if mod.plugin is not None and hasattr(mod.plugin, "register_widgets"):
                mod.plugin.register_widgets(registry=widget_registry)

    def register_views(self, view_registry: ViewRegistry) -> None:
        for mod in self._loaded:
            if mod.plugin is not None and hasattr(mod.plugin, "register_views"):
                mod.plugin.register_views(registry=view_registry)

    def extend_views(self, view_registry: ViewRegistry) -> None:
        """Run view extensions strictly in topological DAG dependency order."""
        for mod in self._loaded:
            if mod.plugin is not None and hasattr(mod.plugin, "extend_views"):
                mod.plugin.extend_views(registry=view_registry)

    def extend_models(self, extension_registry: Any) -> None:
        """Run cross-module model extensions strictly in topological DAG dependency order."""
        for mod in self._loaded:
            if mod.plugin is not None and hasattr(mod.plugin, "extend_models"):
                mod.plugin.extend_models(registry=extension_registry)
