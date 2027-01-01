"""Stage 2 discovery & paid/social search adapters for `modules/ai_sales`."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import httpx
import structlog

from modules.ai_sales.adapters_registry import adapter_registry
from modules.ai_sales.providers import (
    BraveSearchProvider,
    LiveSearchResult,
    SerperSearchProvider,
    extract_clean_domain,
)

logger = structlog.get_logger(__name__)

GOOGLE_PLACES_FIELD_MASK = (
    "places.displayName,places.formattedAddress,places.websiteUri,"
    "places.nationalPhoneNumber,places.rating,places.userRatingCount,places.googleMapsUri"
)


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
                    logger.warning("google_places_http_error", status=resp.status_code, query=query)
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
                    logger.warning("apify_http_error", status=resp.status_code, actor_id=self.actor_id)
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
                    logger.warning("meta_ad_library_http_error", status=resp.status_code, query=query)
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
