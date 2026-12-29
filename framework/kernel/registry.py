from __future__ import annotations

from collections.abc import Callable
from typing import Any

from framework.kernel.errors import AppError


class ProviderRegistry:
    """Hexagonal port/adapter registry preventing vendor lock-in across all platform capabilities."""

    def __init__(self) -> None:
        self._providers: dict[str, dict[str, Callable[..., Any]]] = {}

    def register(self, port_name: str, provider_name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def _decorator(factory: Callable[..., Any]) -> Callable[..., Any]:
            self._providers.setdefault(port_name, {})[provider_name] = factory
            return factory

        return _decorator

    def resolve(self, port_name: str, provider_name: str, config: dict[str, Any] | None = None) -> Any:
        port_map = self._providers.get(port_name, {})
        if provider_name not in port_map:
            raise AppError(
                "registry.provider_not_found",
                status_code=404,
                params={"port": port_name, "provider": provider_name},
            )
        factory = port_map[provider_name]
        return factory(**(config or {}))

    def list_providers(self) -> dict[str, list[str]]:
        return {port: sorted(entries.keys()) for port, entries in sorted(self._providers.items())}
