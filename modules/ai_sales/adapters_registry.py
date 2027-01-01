"""Core adapter metadata & pluggable registry for `modules/ai_sales`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from modules.ai_sales.providers import (
    BraveSearchProvider,
    MenaPortalsRssProvider,
    OpenStreetMapOverpassProvider,
    SerperSearchProvider,
)

EMAIL_FIND_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


@dataclass(slots=True)
class AdapterSpec:
    """Declarative metadata for a pluggable AI Sales stage adapter."""

    id: str
    stage: int  # 2, 3, 4, 5, 7, 8
    category: str  # search | scraper | enrichment | email_verify | llm | channel | crm
    label_key: str
    tier: str  # free | key | byok | crm
    secret_field: str = ""  # key inside tenant vault (`ai_sales:providers` or `odoo:connection`)
    feature_flag: str = ""  # optional Odoo-style flag that gates this adapter
    adapter_cls: type[Any] | None = None


@dataclass(slots=True)
class WebProfileResult:
    base_url: str
    domain: str
    pages_visited: list[str] = field(default_factory=list)
    combined_text: str = ""
    discovered_emails: list[str] = field(default_factory=list)
    detected_erp: str | None = None
    technologies: list[str] = field(default_factory=list)
    careers_page_found: bool = False


class AISalesAdapterRegistry:
    """Clean, extensible registry for all stage adapters (add new tool or disable existing tool dynamically)."""

    def __init__(self) -> None:
        self._specs: dict[str, AdapterSpec] = {}

    def register(
        self,
        adapter_id: str,
        *,
        stage: int,
        category: str,
        label_key: str,
        tier: str = "free",
        secret_field: str = "",
        feature_flag: str = "",
    ) -> Any:
        def _decorator(cls: type[Any]) -> type[Any]:
            self._specs[adapter_id] = AdapterSpec(
                id=adapter_id,
                stage=stage,
                category=category,
                label_key=label_key,
                tier=tier,
                secret_field=secret_field,
                feature_flag=feature_flag,
                adapter_cls=cls,
            )
            return cls

        return _decorator

    def get(self, adapter_id: str) -> AdapterSpec | None:
        return self._specs.get(adapter_id)

    def list_all(self) -> list[AdapterSpec]:
        return sorted(self._specs.values(), key=lambda s: (s.stage, s.category, s.id))

    def list_for_stage(self, stage: int, *, disabled: set[str] | None = None) -> list[AdapterSpec]:
        off = disabled or set()
        return [s for s in self.list_all() if s.stage == stage and s.id not in off]

    def resolve(self, adapter_id: str, **kwargs: Any) -> Any:
        spec = self._specs.get(adapter_id)
        if spec is None or spec.adapter_cls is None:
            raise KeyError(f"Unknown AI Sales adapter: {adapter_id}")
        return spec.adapter_cls(**kwargs)


adapter_registry = AISalesAdapterRegistry()

# Register core Stage 2 providers implemented in `modules.ai_sales.providers`
adapter_registry.register(
    "osm_overpass",
    stage=2,
    category="search",
    label_key="ai_sales.provider_osm_overpass",
    tier="free",
    secret_field="osm_overpass_endpoint",
)(OpenStreetMapOverpassProvider)
adapter_registry.register(
    "mena_portals",
    stage=2,
    category="search",
    label_key="ai_sales.provider_mena_portals",
    tier="free",
    secret_field="mena_portals_feed_url",
)(MenaPortalsRssProvider)
adapter_registry.register(
    "brave",
    stage=2,
    category="search",
    label_key="ai_sales.provider_brave",
    tier="key",
    secret_field="brave_api_key",
    feature_flag="feat_paid_discovery_waterfall",
)(BraveSearchProvider)
adapter_registry.register(
    "serper",
    stage=2,
    category="search",
    label_key="ai_sales.provider_serper",
    tier="key",
    secret_field="serper_api_key",
    feature_flag="feat_paid_discovery_waterfall",
)(SerperSearchProvider)
