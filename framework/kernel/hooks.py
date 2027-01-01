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
    def register_menus(self, registry: Any) -> None:
        """Register hierarchical MenuItems into MenuRegistry."""

    @hookspec
    def register_providers(self, registry: Any) -> None:
        """Register custom adapters into ProviderRegistry."""

    @hookspec
    def register_routes(self, app: Any) -> None:
        """Mount module-owned FastAPI API or web routes onto the application."""

    @hookspec
    def register_action_handlers(self, handlers: dict[str, Any]) -> None:
        """Register action data/view handlers keyed by ActionDefinition.id."""

    @hookspec
    def register_widgets(self, registry: Any) -> None:
        """Register custom field widget definitions into WidgetRegistry."""

    @hookspec
    def register_views(self, registry: Any) -> None:
        """Register declarative FormViews into ViewRegistry."""

    @hookspec
    def extend_views(self, registry: Any) -> None:
        """Programmatically extend existing FormViews (Odoo inherit_id replacement, zero XPath)."""

    @hookspec
    def extend_models(self, registry: Any) -> None:
        """Programmatically extend other modules' models with extra fields, computed, onchange & hooks."""

    @hookspec
    def on_event(self, event: Any) -> None:
        """React to a published DomainEvent asynchronously or synchronously."""
