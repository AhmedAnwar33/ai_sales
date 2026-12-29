from __future__ import annotations

from typing import Any

import pluggy

HOOK_NAMESPACE = "ai_first_platform"
hookspec = pluggy.HookspecMarker(HOOK_NAMESPACE)
hookimpl = pluggy.HookimplMarker(HOOK_NAMESPACE)


class PlatformHookSpec:
    """Extension points implemented by isolated business modules under modules/."""

    @hookspec
    def register_module(self) -> Any:
        """Return the module's validated ModuleManifest."""

    @hookspec
    def register_actions(self, registry: Any) -> None:
        """Register Odoo 18+ declarative URL actions into ActionRegistry."""

    @hookspec
    def register_providers(self, registry: Any) -> None:
        """Register custom adapters into ProviderRegistry."""

    @hookspec
    def on_event(self, event: Any) -> None:
        """React to a published DomainEvent asynchronously or synchronously."""
