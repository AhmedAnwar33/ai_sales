"""Pluggable Adapter Registry facade for `modules/ai_sales`.

Submodules:
- `adapters_registry.py`   — `AdapterSpec`, `WebProfileResult`, `AISalesAdapterRegistry`, `adapter_registry`
- `adapters_discovery.py`  — Stage 2 search/discovery adapters (Google Places, Apify, Meta Ads, Social)
- `adapters_enrichment.py` — Stage 3/4 profilers, BYOK enrichment & Reacher email verification
- `adapters_outreach.py`   — Stage 7 channels, bounce/OOO detection & Stage 5/8 LLM/CRM handover
"""

from __future__ import annotations

from modules.ai_sales.adapters_discovery import (
    GOOGLE_PLACES_FIELD_MASK,
    ApifyActorProvider,
    GooglePlacesProvider,
    IndexedSocialIntentProvider,
    MetaAdLibraryProvider,
)
from modules.ai_sales.adapters_enrichment import (
    DISPOSABLE_DOMAINS,
    ROLE_PREFIXES,
    SUBPAGE_HINTS,
    BYOKApolloProvider,
    BYOKHunterProvider,
    FirecrawlJSProfilerAdapter,
    PoliteWebProfilerAdapter,
    ReacherEmailVerifier,
)
from modules.ai_sales.adapters_outreach import (
    Email1to1Dispatcher,
    GeminiLLMGatewayRef,
    HubSpotCRMAdapter,
    LinkedInAssistedAdapter,
    LocalWorkspaceCRMRef,
    Odoo19CRMAdapterRef,
    WhatsAppOptInAdapter,
    detect_bounce_or_ooo,
)
from modules.ai_sales.adapters_registry import (
    EMAIL_FIND_RE,
    AdapterSpec,
    AISalesAdapterRegistry,
    WebProfileResult,
    adapter_registry,
)

__all__ = [
    "DISPOSABLE_DOMAINS",
    "EMAIL_FIND_RE",
    "GOOGLE_PLACES_FIELD_MASK",
    "ROLE_PREFIXES",
    "SUBPAGE_HINTS",
    "AISalesAdapterRegistry",
    "AdapterSpec",
    "ApifyActorProvider",
    "BYOKApolloProvider",
    "BYOKHunterProvider",
    "Email1to1Dispatcher",
    "FirecrawlJSProfilerAdapter",
    "GeminiLLMGatewayRef",
    "GooglePlacesProvider",
    "HubSpotCRMAdapter",
    "IndexedSocialIntentProvider",
    "LinkedInAssistedAdapter",
    "LocalWorkspaceCRMRef",
    "MetaAdLibraryProvider",
    "Odoo19CRMAdapterRef",
    "PoliteWebProfilerAdapter",
    "ReacherEmailVerifier",
    "WebProfileResult",
    "WhatsAppOptInAdapter",
    "adapter_registry",
    "detect_bounce_or_ooo",
]
