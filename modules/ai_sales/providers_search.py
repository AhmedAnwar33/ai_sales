"""Stage 2 live search & discovery providers (OSM Overpass, Brave, Serper, MENA RSS)."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote_plus, urlparse

import httpx
import structlog

from modules.ai_sales.providers_catalog import (
    CITY_BBOXES,
    COUNTRY_BBOXES,
    FREE_DOMAINS,
    NOISE_DOMAINS_OR_NAMES,
    OVERPASS_ENDPOINTS,
    SECTOR_FILTERS,
)

logger = structlog.get_logger(__name__)


@dataclass(slots=True)
class LiveSearchResult:
    title: str
    url: str
    snippet: str
    source_provider: str
    published_at: str = ""
    company_name: str = ""
    domain: str = ""
    city: str = ""
    email_hint: str = ""
    phone_hint: str = ""


def extract_clean_domain(url: str, fallback_name: str = "", fallback_idx: int = 1) -> str:
    raw = (url or "").strip()
    if raw and "://" not in raw:
        raw = f"https://{raw}"
    host = urlparse(raw).netloc.lower().removeprefix("www.")
    if host and "." in host and host not in FREE_DOMAINS and host not in (
        "openstreetmap.org",
        "news.google.com",
        "maps.google.com",
    ):
        return host
    slug = re.sub(r"[^a-z0-9]+", "-", fallback_name.lower()).strip("-")[:24] or f"lead-{fallback_idx}"
    return f"{slug}.eg.local"


class OpenStreetMapOverpassProvider:
    """$0 ODbL-compliant live business discovery adapter via OpenStreetMap Overpass API."""

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        timeout: float = 12.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint or OVERPASS_ENDPOINTS[0]
        self.timeout = timeout
        self._transport = transport

    @classmethod
    def resolve_bboxes(cls, country: str, cities: list[str] | None = None) -> list[tuple[float, float, float, float]]:
        boxes: list[tuple[float, float, float, float]] = []
        for city in cities or []:
            key = city.strip().lower()
            if key in CITY_BBOXES and CITY_BBOXES[key] not in boxes:
                boxes.append(CITY_BBOXES[key])
        if not boxes:
            boxes.append(COUNTRY_BBOXES.get(country.upper(), COUNTRY_BBOXES["EG"]))
        return boxes[:3]

    @classmethod
    def build_overpass_ql(
        cls,
        *,
        country: str,
        sector: str,
        limit: int = 20,
        cities: list[str] | None = None,
    ) -> str:
        boxes = cls.resolve_bboxes(country, cities)
        regex = SECTOR_FILTERS.get(sector.lower(), SECTOR_FILTERS["construction"])
        clauses: list[str] = []
        for south, west, north, east in boxes:
            if sector.lower() == "car_rental":
                clauses.append(f'nwr["amenity"="car_rental"]({south},{west},{north},{east});')
            else:
                clauses.append(f'nwr["office"="construction"]({south},{west},{north},{east});')
                clauses.append(
                    f'nwr["office"~"construction|company|architect|engineer|estate_agent",i]["name"~"{regex}",i]'
                    f"({south},{west},{north},{east});"
                )
        body = "\n".join(clauses)
        return f"[out:json][timeout:12];\n(\n{body}\n);\nout center {max(limit, 20)};"

    @classmethod
    def parse_elements(
        cls,
        elements: list[dict[str, Any]],
        *,
        country: str,
        sector: str,
        limit: int = 10,
    ) -> list[LiveSearchResult]:
        seen: set[str] = set()
        with_web: list[LiveSearchResult] = []
        without_web: list[LiveSearchResult] = []
        now_iso = datetime.now(UTC).date().isoformat()

        for idx, el in enumerate(elements, start=1):
            tags = el.get("tags") or {}
            name = str(tags.get("name:ar") or tags.get("name") or tags.get("name:en") or "").strip()
            if len(name) < 3:
                continue
            low = name.lower()
            raw_web = str(tags.get("website") or tags.get("contact:website") or "").strip()
            if any(noise in f"{low} {raw_web.lower()}" for noise in NOISE_DOMAINS_OR_NAMES):
                continue
            if low in seen:
                continue
            seen.add(low)

            phone = str(tags.get("phone") or tags.get("contact:phone") or "").strip()
            email = str(tags.get("email") or tags.get("contact:email") or "").strip()
            city = str(tags.get("addr:city") or ("Cairo" if country.upper() == "EG" else "Riyadh")).strip()
            url = raw_web if raw_web.startswith(("http://", "https://")) else (f"https://{raw_web}" if raw_web else "")
            if not url:
                url = f"https://www.openstreetmap.org/{el.get('type', 'node')}/{el.get('id', idx)}"
            domain = extract_clean_domain(url, name, idx)
            parts = [f"OpenStreetMap ({sector}) — {city} ({country.upper()})"]
            if raw_web:
                parts.append(f"Website: {url}")
            if email:
                parts.append(f"Email: {email}")
            if phone:
                parts.append(f"Phone: {phone}")

            item = LiveSearchResult(
                title=f"{name} — {sector}",
                url=url,
                snippet=" | ".join(parts),
                source_provider="osm_overpass",
                published_at=now_iso,
                company_name=name,
                domain=domain,
                city=city,
                email_hint=email,
                phone_hint=phone,
            )
            (with_web if raw_web else without_web).append(item)

        return (with_web + without_web)[:limit]

    async def search(
        self,
        *,
        sector: str,
        country: str = "EG",
        cities: list[str] | None = None,
        limit: int = 8,
    ) -> list[LiveSearchResult]:
        ql = self.build_overpass_ql(country=country, sector=sector, limit=max(limit * 2, 20), cities=cities)
        endpoints = [self.endpoint] + [ep for ep in OVERPASS_ENDPOINTS if ep != self.endpoint]
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self.timeout,
            headers={"User-Agent": "AIFirstPlatform-Discovery/1.0", "Accept": "application/json"},
        ) as client:
            for ep in endpoints:
                try:
                    resp = await client.post(ep, data={"data": ql})
                    if resp.status_code >= 400:
                        continue
                    elements = resp.json().get("elements", [])
                    parsed = self.parse_elements(elements, country=country, sector=sector, limit=limit)
                    if parsed:
                        return parsed
                except Exception as exc:  # noqa: BLE001
                    logger.warning("osm_overpass_endpoint_failed", endpoint=ep, error=str(exc))
                    continue
        return []


class BraveSearchProvider:
    """SaaS-clean live search adapter using Brave Web Search API."""

    def __init__(
        self,
        api_key: str = "",
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = (api_key or os.environ.get("BRAVE_API_KEY", "")).strip()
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
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self.timeout,
                headers={"User-Agent": "AIFirstPlatform-Discovery/1.0", "Accept": "application/json"},
            ) as client:
                resp = await client.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
                    params={"q": query, "country": country.lower(), "search_lang": language, "count": min(limit, 20)},
                )
                if resp.status_code >= 400:
                    return []
                data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("brave_search_failed", query=query, error=str(exc))
            return []

        results: list[LiveSearchResult] = []
        for idx, item in enumerate(data.get("web", {}).get("results", [])[:limit], start=1):
            url = str(item.get("url") or "")
            title = str(item.get("title") or "").strip()
            if not title or any(n in f"{title.lower()} {url.lower()}" for n in NOISE_DOMAINS_OR_NAMES):
                continue
            results.append(
                LiveSearchResult(
                    title=title,
                    url=url,
                    snippet=str(item.get("description") or ""),
                    source_provider="brave",
                    published_at=str(item.get("age") or ""),
                    company_name=title.split("|")[0].split("-")[0].strip()[:120],
                    domain=extract_clean_domain(url, title, idx),
                )
            )
        return results


class SerperSearchProvider:
    """Drop-in Google Search API adapter using Serper.dev."""

    def __init__(
        self,
        api_key: str = "",
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = (api_key or os.environ.get("SERPER_API_KEY", "")).strip()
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
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self.timeout,
                headers={"User-Agent": "AIFirstPlatform-Discovery/1.0", "Accept": "application/json"},
            ) as client:
                resp = await client.post(
                    "https://google.serper.dev/search",
                    headers={"X-API-KEY": self.api_key, "Content-Type": "application/json"},
                    json={"q": query, "gl": country.lower(), "hl": language, "num": min(limit, 20)},
                )
                if resp.status_code >= 400:
                    return []
                data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("serper_search_failed", query=query, error=str(exc))
            return []

        results: list[LiveSearchResult] = []
        for idx, item in enumerate(data.get("organic", [])[:limit], start=1):
            url = str(item.get("link") or "")
            title = str(item.get("title") or "").strip()
            if not title or any(n in f"{title.lower()} {url.lower()}" for n in NOISE_DOMAINS_OR_NAMES):
                continue
            results.append(
                LiveSearchResult(
                    title=title,
                    url=url,
                    snippet=str(item.get("snippet") or ""),
                    source_provider="serper",
                    published_at=str(item.get("date") or ""),
                    company_name=title.split("|")[0].split("-")[0].strip()[:120],
                    domain=extract_clean_domain(url, title, idx),
                )
            )
        return results


class MenaPortalsRssProvider:
    """$0 MENA News & Tenders RSS signal fetcher."""

    def __init__(self, *, timeout: float = 10.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.timeout = timeout
        self._transport = transport

    @staticmethod
    def parse_rss_xml(xml_text: str, limit: int = 6) -> list[LiveSearchResult]:
        results: list[LiveSearchResult] = []
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return results
        for idx, item in enumerate(root.findall(".//item")[:limit], start=1):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or title).strip()
            pub_date = (item.findtext("pubDate") or datetime.now(UTC).date().isoformat()).strip()
            if title and link:
                results.append(
                    LiveSearchResult(
                        title=title[:180],
                        url=link,
                        snippet=re.sub(r"<[^>]+>", " ", desc)[:260],
                        source_provider="mena_portals",
                        published_at=pub_date[:32],
                        company_name=title.split("-")[0].strip()[:120],
                        domain=extract_clean_domain(link, title, idx),
                    )
                )
        return results

    async def search(
        self,
        query: str,
        *,
        country: str = "EG",
        language: str = "ar",
        limit: int = 5,
    ) -> list[LiveSearchResult]:
        gl = country.upper() if country.upper() in ("EG", "SA", "AE") else "EG"
        ceid = f"{gl}:ar" if language == "ar" else f"{gl}:en"
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl={language}&gl={gl}&ceid={ceid}"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self.timeout,
                headers={"User-Agent": "AIFirstPlatform-Discovery/1.0", "Accept": "application/json"},
            ) as client:
                resp = await client.get(rss_url)
                if resp.status_code >= 400:
                    return []
                return self.parse_rss_xml(resp.text, limit=limit)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mena_rss_search_failed", query=query, error=str(exc))
            return []


__all__ = [
    "BraveSearchProvider",
    "LiveSearchResult",
    "MenaPortalsRssProvider",
    "OpenStreetMapOverpassProvider",
    "SerperSearchProvider",
    "extract_clean_domain",
]
