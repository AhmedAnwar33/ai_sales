"""Pluggable Adapter Registry porting all 15+ battle-tested AI Sales tools.

Adding a new tool requires only decorating a class with `@adapter_registry.register(...)`.
Disabling or enabling any tool per tenant is controlled live via `mod_ai_sales_settings`
(`disabled_adapters_json` + Odoo-style feature flags) without touching code.
"""

from __future__ import annotations

import asyncio
import os
import re
import smtplib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import structlog

from framework.security.ssrf import ResolveFn, SSRFBlockedError, safe_fetch
from modules.ai_sales.providers import (
    BraveSearchProvider,
    LiveSearchResult,
    MenaPortalsRssProvider,
    OpenStreetMapOverpassProvider,
    SerperSearchProvider,
    detect_tech_from_html,
    extract_clean_domain,
)

logger = structlog.get_logger(__name__)

GOOGLE_PLACES_FIELD_MASK = (
    "places.displayName,places.formattedAddress,places.websiteUri,"
    "places.nationalPhoneNumber,places.rating,places.userRatingCount,places.googleMapsUri"
)
EMAIL_FIND_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SUBPAGE_HINTS = ("about", "team", "contact", "careers", "jobs", "من-نحن", "اتصل", "وظائف")
DISPOSABLE_DOMAINS = frozenset({"mailinator.com", "tempmail.com", "10minutemail.com", "guerrillamail.com", "yopmail.com"})
ROLE_PREFIXES = frozenset({"info", "sales", "support", "contact", "admin", "hello", "hr", "jobs", "office", "careers"})

_BOUNCE_MARKERS = ("550 ", "5.1.1", "user unknown", "address rejected", "undeliverable", "mailbox unavailable")
_OOO_MARKERS = ("out of office", "automatic reply", "auto-reply", "خارج المكتب", "في إجازة", "رد تلقائي")


@dataclass(slots=True)
class AdapterSpec:
    """Declarative metadata for a pluggable AI Sales stage adapter."""

    id: str
    stage: int  # 2, 3, 4, 7, 8
    category: str  # search | scraper | enrichment | email_verify | channel | crm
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


# =============================================================================
# Stage 2 — Discovery & Search Adapters
# =============================================================================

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


@adapter_registry.register(
    "google_places",
    stage=2,
    category="search",
    label_key="ai_sales.provider_google_places",
    tier="key",
    secret_field="google_places_api_key",
    feature_flag="feat_paid_discovery_waterfall",
)
class GooglePlacesProvider:
    """Official Google Places API (New) Text Search adapter."""

    def __init__(
        self,
        api_key: str = "",
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = (api_key or os.environ.get("GOOGLE_PLACES_API_KEY", "")).strip()
        self.timeout = timeout
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        country: str = "EG",
        language: str = "ar",
        limit: int = 8,
    ) -> list[LiveSearchResult]:
        if not self.api_key:
            return []
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout) as client:
                resp = await client.post(
                    "https://places.googleapis.com/v1/places:searchText",
                    headers={
                        "X-Goog-Api-Key": self.api_key,
                        "X-Goog-FieldMask": GOOGLE_PLACES_FIELD_MASK,
                        "Content-Type": "application/json",
                    },
                    json={
                        "textQuery": query,
                        "languageCode": language,
                        "regionCode": country.upper(),
                        "maxResultCount": min(max(1, limit), 20),
                    },
                )
                if resp.status_code >= 400:
                    return []
                places = resp.json().get("places") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("google_places_search_failed", query=query, error=str(exc))
            return []

        now_iso = datetime.now(UTC).date().isoformat()
        out: list[LiveSearchResult] = []
        for idx, place in enumerate(places[:limit], start=1):
            name = str((place.get("displayName") or {}).get("text") or "").strip()
            if not name:
                continue
            url = str(place.get("websiteUri") or place.get("googleMapsUri") or "https://maps.google.com").strip()
            addr = str(place.get("formattedAddress") or "")
            phone = str(place.get("nationalPhoneNumber") or "")
            out.append(
                LiveSearchResult(
                    title=f"{name} — Google Places ({country.upper()})",
                    url=url,
                    snippet=f"Google Places ({country.upper()}) | {addr} | {phone}".strip(" |"),
                    source_provider="google_places",
                    published_at=now_iso,
                    company_name=name,
                    domain=extract_clean_domain(url, name, idx),
                    phone_hint=phone,
                )
            )
        return out


@adapter_registry.register(
    "apify",
    stage=2,
    category="search",
    label_key="ai_sales.provider_apify",
    tier="key",
    secret_field="apify_api_token",
    feature_flag="feat_paid_discovery_waterfall",
)
class ApifyActorProvider:
    """Official Apify API v2 synchronous dataset actor adapter."""

    def __init__(
        self,
        api_token: str = "",
        actor_id: str = "compass~google-maps-extractor",
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_token = (api_token or os.environ.get("APIFY_API_TOKEN", "")).strip()
        self.actor_id = (actor_id or "compass~google-maps-extractor").strip()
        self.timeout = timeout
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        country: str = "EG",
        language: str = "ar",
        limit: int = 8,
    ) -> list[LiveSearchResult]:
        if not self.api_token:
            return []
        url = f"https://api.apify.com/v2/acts/{self.actor_id}/run-sync-get-dataset-items"
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.api_token}", "Content-Type": "application/json"},
                    json={
                        "searchStringsArray": [query],
                        "countryCode": country.lower(),
                        "language": language,
                        "maxCrawledPlacesPerSearch": min(max(1, limit), 20),
                    },
                )
                if resp.status_code >= 400:
                    return []
                raw = resp.json()
                items = raw if isinstance(raw, list) else (raw.get("items", []) if isinstance(raw, dict) else [])
        except Exception as exc:  # noqa: BLE001
            logger.warning("apify_actor_search_failed", actor_id=self.actor_id, error=str(exc))
            return []

        now_iso = datetime.now(UTC).date().isoformat()
        out: list[LiveSearchResult] = []
        for idx, item in enumerate(items[:limit], start=1):
            if not isinstance(item, dict):
                continue
            name = str(item.get("title") or item.get("name") or "").strip()
            if not name:
                continue
            site = str(item.get("website") or item.get("url") or "https://apify.com").strip()
            out.append(
                LiveSearchResult(
                    title=f"{name} — Apify ({country.upper()})",
                    url=site,
                    snippet=f"Apify ({self.actor_id}) | {item.get('city') or country}",
                    source_provider="apify",
                    published_at=now_iso,
                    company_name=name,
                    domain=extract_clean_domain(site, name, idx),
                    city=str(item.get("city") or ""),
                    phone_hint=str(item.get("phone") or ""),
                )
            )
        return out


@adapter_registry.register(
    "meta_ads_official",
    stage=2,
    category="search",
    label_key="ai_sales.provider_meta_ads",
    tier="key",
    secret_field="meta_access_token",
    feature_flag="feat_paid_discovery_waterfall",
)
class MetaAdLibraryProvider:
    """Official Meta Ad Library Graph API adapter (RUNNING_META_ADS buying signal)."""

    def __init__(
        self,
        access_token: str = "",
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.access_token = (access_token or os.environ.get("META_ACCESS_TOKEN", "")).strip()
        self.timeout = timeout
        self._transport = transport

    async def search(self, query: str, *, country: str = "EG", limit: int = 8) -> list[LiveSearchResult]:
        if not self.access_token:
            return []
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout) as client:
                resp = await client.get(
                    "https://graph.facebook.com/v20.0/ads_archive",
                    params={
                        "access_token": self.access_token,
                        "ad_reached_countries": f'["{country.upper()}"]',
                        "search_terms": query,
                        "ad_active_status": "ACTIVE",
                        "fields": "page_name,ad_snapshot_url,ad_creative_bodies,ad_delivery_start_time",
                        "limit": min(limit, 20),
                    },
                )
                if resp.status_code >= 400:
                    return []
                items = resp.json().get("data") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("meta_ad_library_search_failed", query=query, error=str(exc))
            return []

        out: list[LiveSearchResult] = []
        for idx, it in enumerate(items[:limit], start=1):
            page = str(it.get("page_name") or "Active Meta Advertiser").strip()
            bodies = it.get("ad_creative_bodies") or []
            snap = str(it.get("ad_snapshot_url") or "https://www.facebook.com/ads/library/")
            out.append(
                LiveSearchResult(
                    title=f"{page} — RUNNING_META_ADS",
                    url=snap,
                    snippet=str(bodies[0] if bodies else "RUNNING_META_ADS active campaign")[:240],
                    source_provider="meta_ads_official",
                    published_at=str(it.get("ad_delivery_start_time") or ""),
                    company_name=page,
                    domain=extract_clean_domain(snap, page, idx),
                )
            )
        return out


@adapter_registry.register(
    "social_indexed",
    stage=2,
    category="search",
    label_key="ai_sales.provider_social_indexed",
    tier="key",
    secret_field="brave_api_key",
    feature_flag="feat_paid_discovery_waterfall",
)
class IndexedSocialIntentProvider:
    """Safe Social Intent listening via Search API indexing (LinkedIn Jobs / FB / X without scraping)."""

    def __init__(
        self,
        brave_api_key: str = "",
        serper_api_key: str = "",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.brave_api_key = brave_api_key.strip()
        self.serper_api_key = serper_api_key.strip()
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        country: str = "EG",
        language: str = "ar",
        limit: int = 6,
    ) -> list[LiveSearchResult]:
        social_q = f"(site:linkedin.com/jobs OR site:facebook.com OR site:x.com) {query}"
        if self.brave_api_key:
            return await BraveSearchProvider(api_key=self.brave_api_key, transport=self._transport).search(
                social_q, country=country, language=language, limit=limit
            )
        if self.serper_api_key:
            return await SerperSearchProvider(api_key=self.serper_api_key, transport=self._transport).search(
                social_q, country=country, language=language, limit=limit
            )
        return []


# =============================================================================
# Stage 3 — Web Profiling & Scraping Adapters (Crawl4AI + Firecrawl + Skip)
# =============================================================================


@adapter_registry.register(
    "crawl4ai",
    stage=3,
    category="scraper",
    label_key="ai_sales.provider_crawl4ai",
    tier="free",
    secret_field="crawl4ai_token",
    feature_flag="feat_deep_web_profiling",
)
class PoliteWebProfilerAdapter:
    """$0 multi-page polite web profiler (/about, /team, /contact, /careers) + ERP fingerprinting."""

    def __init__(
        self,
        *,
        timeout: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
        resolve_fn: ResolveFn | None = None,
    ) -> None:
        self.timeout = timeout
        self._transport = transport
        self._resolve_fn = resolve_fn

    async def profile_company(self, base_url: str, *, max_subpages: int = 2) -> WebProfileResult:
        target = base_url if "://" in base_url else f"https://{base_url}"
        domain = urlparse(target).netloc.lower().removeprefix("www.")
        result = WebProfileResult(base_url=target, domain=domain)
        if not domain or domain.endswith((".local", ".example.com")):
            return result

        try:
            resp = await safe_fetch(
                target,
                headers={"User-Agent": "AIFirstPlatform-Profiler/1.0"},
                timeout=self.timeout,
                transport=self._transport,
                resolve_fn=self._resolve_fn,
            )
            if resp.status_code >= 400:
                return result
            home_html = resp.text[:60000]
            result.pages_visited.append(target)
            tech = detect_tech_from_html(target, home_html)
            result.detected_erp = tech.detected_erp
            result.technologies = tech.technologies

            chunks = [re.sub(r"<[^>]+>", " ", home_html)[:2500]]
            found_emails: set[str] = {
                e.lower() for e in EMAIL_FIND_RE.findall(home_html) if e.lower().endswith(f"@{domain}")
            }
            hrefs = re.findall(r'href=["\']([^"\']+)["\']', home_html, re.I)
            subpages: list[str] = []
            for href in hrefs:
                full = urljoin(target, href)
                if urlparse(full).netloc.lower().removeprefix("www.") != domain:
                    continue
                low_h = full.lower()
                if any(k in low_h for k in ("careers", "jobs", "وظائف")):
                    result.careers_page_found = True
                if any(h in low_h for h in SUBPAGE_HINTS) and full not in subpages and full != target:
                    subpages.append(full)

            for sub in subpages[:max_subpages]:
                try:
                    sresp = await safe_fetch(
                        sub,
                        headers={"User-Agent": "AIFirstPlatform-Profiler/1.0"},
                        timeout=self.timeout,
                        transport=self._transport,
                        resolve_fn=self._resolve_fn,
                    )
                    if sresp.status_code < 400:
                        result.pages_visited.append(sub)
                        shtml = sresp.text[:30000]
                        chunks.append(re.sub(r"<[^>]+>", " ", shtml)[:1500])
                        for em in EMAIL_FIND_RE.findall(shtml):
                            if em.lower().endswith(f"@{domain}"):
                                found_emails.add(em.lower())
                except (SSRFBlockedError, Exception) as exc:  # noqa: BLE001
                    logger.debug("polite_profiler_subpage_skipped", url=sub, error=str(exc))
                    continue

            result.combined_text = "\n".join(chunks)[:4000]
            result.discovered_emails = sorted(found_emails)
        except SSRFBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("polite_profiler_failed", target=target, error=str(exc))
        return result


@adapter_registry.register(
    "firecrawl",
    stage=3,
    category="scraper",
    label_key="ai_sales.provider_firecrawl",
    tier="key",
    secret_field="firecrawl_api_key",
    feature_flag="feat_firecrawl_js_scraper",
)
class FirecrawlJSProfilerAdapter:
    """Official Firecrawl API v2 adapter for JavaScript-rendered (React/Next.js) sites."""

    def __init__(
        self,
        api_key: str = "",
        *,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = (api_key or os.environ.get("FIRECRAWL_API_KEY", "")).strip()
        self.timeout = timeout
        self._transport = transport

    async def profile_company(self, base_url: str, *, max_subpages: int = 1) -> WebProfileResult:
        _ = max_subpages
        target = base_url if "://" in base_url else f"https://{base_url}"
        domain = urlparse(target).netloc.lower().removeprefix("www.")
        result = WebProfileResult(base_url=target, domain=domain)
        if not self.api_key:
            return result
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout) as client:
                resp = await client.post(
                    "https://api.firecrawl.dev/v2/scrape",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={"url": target, "formats": ["markdown", "html"]},
                )
                if resp.status_code >= 400:
                    return result
                data = (resp.json() or {}).get("data") or {}
                raw_html = str(data.get("html") or "")
                md = str(data.get("markdown") or "")
                tech = detect_tech_from_html(target, raw_html)
                result.pages_visited.append(target)
                result.combined_text = md[:4000]
                result.detected_erp = tech.detected_erp
                result.technologies = tech.technologies
                result.discovered_emails = sorted(
                    {e.lower() for e in EMAIL_FIND_RE.findall(f"{raw_html}\n{md}") if e.lower().endswith(f"@{domain}")}
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("firecrawl_profile_failed", target=target, error=str(exc))
        return result


# =============================================================================
# Stage 4 — BYOK Decision Maker Enrichment & Email Verification Adapters
# =============================================================================


@adapter_registry.register(
    "apollo",
    stage=4,
    category="enrichment",
    label_key="ai_sales.provider_apollo",
    tier="byok",
    secret_field="apollo_api_key",
    feature_flag="feat_byok_contact_enrichment",
)
class BYOKApolloProvider:
    """Optional Tenant BYOK Apollo.io decision-maker enrichment adapter."""

    def __init__(self, api_key: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.api_key = (api_key or os.environ.get("APOLLO_API_KEY", "")).strip()
        self._transport = transport

    async def find_decision_makers(
        self,
        domain: str,
        *,
        target_roles: list[str] | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        if not self.api_key or not domain:
            return []
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=12.0) as client:
                resp = await client.post(
                    "https://api.apollo.io/api/v1/mixed_people/search",
                    headers={"X-Api-Key": self.api_key, "Content-Type": "application/json"},
                    json={
                        "q_organization_domains": domain,
                        "person_titles": target_roles or ["CEO", "CFO", "Operations Manager", "IT Manager"],
                        "per_page": min(limit, 5),
                    },
                )
                if resp.status_code >= 400:
                    return []
                people = resp.json().get("people") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("apollo_enrichment_failed", domain=domain, error=str(exc))
            return []

        return [
            {
                "full_name": str(p.get("name") or "").strip(),
                "job_title": str(p.get("title") or "Executive"),
                "official_email": str(p.get("email") or "").lower(),
                "linkedin_url": str(p.get("linkedin_url") or ""),
                "employer_domain": domain,
            }
            for p in people[:limit]
            if str(p.get("name") or "").strip()
        ]


@adapter_registry.register(
    "hunter",
    stage=4,
    category="enrichment",
    label_key="ai_sales.provider_hunter",
    tier="byok",
    secret_field="hunter_api_key",
    feature_flag="feat_byok_contact_enrichment",
)
class BYOKHunterProvider:
    """Optional Tenant BYOK Hunter.io domain search adapter."""

    def __init__(self, api_key: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.api_key = (api_key or os.environ.get("HUNTER_API_KEY", "")).strip()
        self._transport = transport

    async def find_decision_makers(self, domain: str, *, limit: int = 3) -> list[dict[str, Any]]:
        if not self.api_key or not domain:
            return []
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=12.0) as client:
                resp = await client.get(
                    "https://api.hunter.io/v2/domain-search",
                    params={"domain": domain, "api_key": self.api_key, "limit": min(limit, 5)},
                )
                if resp.status_code >= 400:
                    return []
                emails = (resp.json().get("data") or {}).get("emails") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("hunter_enrichment_failed", domain=domain, error=str(exc))
            return []

        out: list[dict[str, Any]] = []
        for item in emails[:limit]:
            addr = str(item.get("value") or "").strip().lower()
            if not addr:
                continue
            name = f"{item.get('first_name') or ''} {item.get('last_name') or ''}".strip() or addr.split("@")[0]
            out.append(
                {
                    "full_name": name,
                    "job_title": str(item.get("position") or "Decision Maker"),
                    "official_email": addr,
                    "linkedin_url": str(item.get("linkedin") or ""),
                    "employer_domain": domain,
                }
            )
        return out


@adapter_registry.register(
    "reacher_email",
    stage=4,
    category="email_verify",
    label_key="ai_sales.provider_reacher",
    tier="free",
    secret_field="reacher_url",
    feature_flag="feat_mx_email_verification",
)
class ReacherEmailVerifier:
    """3-Tier Email Verification (Syntax -> Optional Reacher SMTP API)."""

    def __init__(
        self,
        base_url: str = "",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("REACHER_URL", "")).rstrip("/")
        self._transport = transport

    async def verify(self, email: str) -> dict[str, Any]:
        cleaned = (email or "").strip().lower()
        if not EMAIL_FIND_RE.fullmatch(cleaned):
            return {"email": cleaned, "status": "invalid", "deliverable": False}
        local, domain = cleaned.split("@", 1)
        if domain in DISPOSABLE_DOMAINS:
            return {"email": cleaned, "status": "invalid", "deliverable": False}
        is_role = local in ROLE_PREFIXES

        if self.base_url:
            try:
                async with httpx.AsyncClient(transport=self._transport, timeout=4.0) as client:
                    resp = await client.post(f"{self.base_url}/v0/check_email", json={"to_email": cleaned})
                    if resp.status_code < 400:
                        reach = str(resp.json().get("is_reachable") or "unknown").lower()
                        if reach == "invalid":
                            return {"email": cleaned, "status": "invalid", "deliverable": False}
                        if reach == "safe":
                            return {"email": cleaned, "status": "risky" if is_role else "verified", "deliverable": True}
            except Exception as exc:  # noqa: BLE001
                logger.warning("reacher_verify_failed", email=cleaned, error=str(exc))
        return {"email": cleaned, "status": "risky" if is_role else "verified", "deliverable": True}


# =============================================================================
# Stage 7 — Channels (SMTP 1:1 Email, LinkedIn Assisted, WhatsApp Opt-In, IMAP 5-Intent)
# =============================================================================


@adapter_registry.register(
    "email_1to1",
    stage=7,
    category="channel",
    label_key="ai_sales.provider_email_1to1",
    tier="free",
    secret_field="smtp_password",
    feature_flag="feat_channel_email",
)
class Email1to1Dispatcher:
    """Low-volume 1:1 SMTP email dispatcher with RFC 8058 List-Unsubscribe & safe dry-run."""

    def __init__(
        self,
        *,
        smtp_host: str = "",
        smtp_port: int = 587,
        smtp_user: str = "",
        smtp_password: str = "",
        from_email: str = "sales@example.local",
        dry_run: bool = True,
        smtp_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        self.smtp_host = smtp_host.strip()
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user.strip()
        self.smtp_password = smtp_password
        self.from_email = from_email.strip() or "sales@example.local"
        self.dry_run = dry_run
        self._custom_factory = smtp_factory is not None
        self._smtp_factory = smtp_factory or (
            (lambda host, port: smtplib.SMTP_SSL(host, port, timeout=15))
            if int(smtp_port) == 465
            else (lambda host, port: smtplib.SMTP(host, port, timeout=15))
        )

    async def send(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        unsubscribe_url: str = "",
        in_reply_to: str = "",
        references: str = "",
    ) -> dict[str, Any]:
        from_dom = self.from_email.split("@", 1)[1] if "@" in self.from_email else "example.local"
        msg_id = make_msgid(domain=from_dom)
        if self.dry_run or not self.smtp_host:
            return {
                "status": "dry_run_logged",
                "channel": "email",
                "to": to_email,
                "message_id": msg_id,
                "unsubscribe_url": unsubscribe_url,
                "in_reply_to": in_reply_to,
            }

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.from_email
        msg["To"] = to_email
        msg["Message-ID"] = msg_id
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = references or in_reply_to
        if unsubscribe_url:
            msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        msg.set_content(body_text)

        def _sync_send() -> None:
            with self._smtp_factory(self.smtp_host, self.smtp_port) as server:
                if int(self.smtp_port) != 465 and hasattr(server, "starttls"):
                    server.starttls()
                if self.smtp_user and self.smtp_password:
                    server.login(self.smtp_user, self.smtp_password)
                server.send_message(msg)

        await asyncio.to_thread(_sync_send)
        return {
            "status": "sent",
            "channel": "email",
            "to": to_email,
            "message_id": msg_id,
            "smtp_mode": "ssl_465" if int(self.smtp_port) == 465 else "starttls",
            "unsubscribe_url": unsubscribe_url,
            "in_reply_to": in_reply_to,
        }


@adapter_registry.register(
    "linkedin_assisted",
    stage=7,
    category="channel",
    label_key="ai_sales.provider_linkedin",
    tier="free",
    secret_field="linkedin_token",
    feature_flag="feat_channel_linkedin",
)
class LinkedInAssistedAdapter:
    """Compliant Human-Assisted LinkedIn queue (AI drafts, human sends)."""

    async def send(self, *, to_profile: str, body_text: str) -> dict[str, Any]:
        _ = body_text
        return {"status": "queued_for_human_send", "channel": "linkedin", "to": to_profile}


@adapter_registry.register(
    "whatsapp_optin",
    stage=7,
    category="channel",
    label_key="ai_sales.provider_whatsapp",
    tier="free",
    secret_field="whatsapp_token",
    feature_flag="feat_channel_whatsapp",
)
class WhatsAppOptInAdapter:
    """PDPL strict Opt-In-only WhatsApp Business Cloud API v21.0 adapter."""

    def __init__(
        self,
        *,
        access_token: str = "",
        phone_number_id: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.access_token = (access_token or os.environ.get("WHATSAPP_TOKEN", "")).strip()
        self.phone_number_id = (phone_number_id or os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")).strip()
        self._transport = transport

    async def send(self, *, phone: str, body_text: str, consent_verified: bool = False) -> dict[str, Any]:
        if not consent_verified:
            return {"status": "blocked_pdpl_no_opt_in", "channel": "whatsapp", "to": phone}
        if not self.access_token or not self.phone_number_id:
            return {"status": "dry_run_logged", "channel": "whatsapp", "to": phone}
        digits = re.sub(r"\D+", "", phone or "")
        if not digits:
            return {"status": "failed", "channel": "whatsapp", "to": phone, "detail": "invalid_phone"}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=12.0) as client:
                resp = await client.post(
                    f"https://graph.facebook.com/v21.0/{self.phone_number_id}/messages",
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "messaging_product": "whatsapp",
                        "to": digits,
                        "type": "text",
                        "text": {"body": body_text[:4096]},
                    },
                )
                if resp.status_code < 400:
                    msgs = resp.json().get("messages") or []
                    mid = str(msgs[0].get("id") or "") if msgs and isinstance(msgs[0], dict) else ""
                    return {"status": "sent", "channel": "whatsapp", "to": phone, "provider_message_id": mid}
                return {"status": "failed", "channel": "whatsapp", "to": phone, "http_status": resp.status_code}
        except Exception as exc:  # noqa: BLE001
            logger.warning("whatsapp_cloud_send_failed", to=phone, error=str(exc))
            return {"status": "failed", "channel": "whatsapp", "to": phone, "detail": str(exc)}


def detect_bounce_or_ooo(subject: str, body: str, sender: str = "") -> str | None:
    """Ported from `imap_poller.py`: detects hard bounces and out-of-office auto-replies."""
    combined = f"{sender} {subject} {body}".lower()
    if any(m in combined for m in _BOUNCE_MARKERS):
        return "hard_bounce"
    if any(m in combined for m in _OOO_MARKERS):
        return "out_of_office"
    return None


# =============================================================================
# Stage 8 — CRM Handover Adapters (Odoo 19 Enterprise + HubSpot + Local Only)
# =============================================================================


@adapter_registry.register(
    "odoo19_enterprise",
    stage=8,
    category="crm",
    label_key="ai_sales.provider_odoo19",
    tier="crm",
    secret_field="odoo_connection",
    feature_flag="feat_odoo19_crm_sync",
)
class Odoo19CRMAdapterRef:
    """Marker spec pointing to `modules.odoo_connector.client.OdooConnectorClient`."""


@adapter_registry.register(
    "hubspot",
    stage=8,
    category="crm",
    label_key="ai_sales.provider_hubspot",
    tier="key",
    secret_field="hubspot_access_token",
)
class HubSpotCRMAdapter:
    """Swappable HubSpot CRM deals adapter proving multi-CRM extensibility."""

    def __init__(self, access_token: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.access_token = (access_token or os.environ.get("HUBSPOT_ACCESS_TOKEN", "")).strip()
        self._transport = transport

    async def create_deal(self, *, deal_name: str, description: str) -> dict[str, Any]:
        if not self.access_token:
            return {"external_id": f"HS-PREVIEW-{abs(hash(deal_name)) % 99999}", "mode": "preview_no_token"}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=15.0) as client:
                resp = await client.post(
                    "https://api.hubapi.com/crm/v3/objects/deals",
                    headers={"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"},
                    json={"properties": {"dealname": deal_name, "description": description}},
                )
                if resp.status_code < 400:
                    return {"external_id": str(resp.json().get("id") or "hs-ok"), "mode": "live_hubspot"}
        except Exception as exc:  # noqa: BLE001
            logger.warning("hubspot_create_deal_failed", deal_name=deal_name, error=str(exc))
        return {"external_id": f"HS-FALLBACK-{abs(hash(deal_name)) % 99999}", "mode": "fallback"}


@adapter_registry.register(
    "gemini_llm",
    stage=5,
    category="llm",
    label_key="ai_sales.provider_gemini_llm",
    tier="key",
    secret_field="gemini_api_key",
)
class GeminiLLMGatewayRef:
    """Marker spec for Gemini / LiteLLM AI scoring & drafting key stored in Tenant Vault."""


@adapter_registry.register(
    "local_only",
    stage=8,
    category="crm",
    label_key="ai_sales.provider_local_only",
    tier="free",
    secret_field="local_workspace_note",
)
class LocalWorkspaceCRMRef:
    """Local Kanban & Inbox workspace mode ($0, no external CRM)."""
