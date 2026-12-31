"""Battle-tested live search, enrichment, website ICP auto-import, and domain health providers.

Ported cleanly from the proven adapters in `ai_sales_platform` (`osm_overpass`,
`mena_portals`, `brave`, `serper`, `wappalyzer_next`, `domain_health`) with strict
timeout protection, injectable `httpx.AsyncBaseTransport` for deterministic unit tests,
and zero external runtime dependencies beyond `httpx`.
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote_plus, urlparse
from zoneinfo import ZoneInfo

import httpx
import structlog

from framework.security.ssrf import ResolveFn, SSRFBlockedError, safe_fetch

logger = structlog.get_logger(__name__)

OVERPASS_ENDPOINTS: tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

COUNTRY_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "EG": (29.7, 30.8, 31.3, 32.0),
    "SA": (24.4, 46.3, 25.1, 47.1),
    "AE": (24.9, 55.0, 25.4, 55.6),
}

CITY_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "cairo": (29.90, 31.10, 30.22, 31.55),
    "new cairo": (29.95, 31.35, 30.15, 31.72),
    "giza": (29.85, 30.80, 30.12, 31.25),
    "6th of october": (29.85, 30.82, 30.06, 31.08),
    "alexandria": (31.05, 29.75, 31.35, 30.12),
    "mansoura": (30.98, 31.30, 31.12, 31.48),
    "tanta": (30.72, 30.93, 30.86, 31.08),
    "riyadh": (24.45, 46.40, 25.05, 47.05),
    "jeddah": (21.30, 39.05, 21.80, 39.35),
    "dammam": (26.20, 49.90, 26.55, 50.25),
    "khobar": (26.15, 50.08, 26.40, 50.28),
    "dubai": (24.95, 55.10, 25.35, 55.50),
}

SECTOR_FILTERS: dict[str, str] = {
    "construction": "construct|contract|build|engineer|مقاولات|إنشاء|هندسة|تشييد",
    "real_estate": "real estate|develop|property|عقار|تطوير|استثمار عقاري",
    "car_rental": "car rental|rent a car|fleet|تأجير سيارات|ايجار سيارات|ليموزين",
    "manufacturing": "factory|manufactur|industrial|مصنع|تصنيع|صناعات",
    "logistics": "logistics|freight|shipping|شحن|لوجستيات|نقل",
    "healthcare": "hospital|clinic|medical|مستشفى|عيادات|طبي",
}

NOISE_DOMAINS_OR_NAMES: tuple[str, ...] = (
    "aqarmap",
    "freecomp",
    "olx.",
    "wuzzuf",
    "bayt.com",
    "software",
    "برمجيات",
    "شريك أودو",
    "مقهى",
    "مطعم",
)

ERP_SIGNATURES: dict[str, tuple[str, str]] = {
    "odoo": ("Odoo", r"(?:/web/login|/web/database/selector|odoo\.define|web\.assets_frontend)"),
    "sap": ("SAP", r"(?:sap-ui-core|sap/bc/ui5|s4hana)"),
    "dynamics": ("Microsoft Dynamics", r"(?:dynamics\.com|crm\.dynamics|axapta)"),
    "oracle": ("Oracle NetSuite", r"(?:netsuite\.com|oraclecloud)"),
    "zoho": ("Zoho", r"(?:zohocdn|zoho\.com/crm)"),
}

DEFAULT_SENDING_DAYS: tuple[int, ...] = (6, 0, 1, 2, 3)  # Sun-Thu in MENA
FREE_DOMAINS = frozenset({"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "example.com"})

WORKFLOW_STAGES_META: tuple[dict[str, Any], ...] = (
    {"number": 1, "key": "icp_queries", "icon": "ti-target-arrow"},
    {"number": 2, "key": "discovery", "icon": "ti-world-search"},
    {"number": 3, "key": "profiling", "icon": "ti-browser-check"},
    {"number": 4, "key": "enrich_verify", "icon": "ti-user-check"},
    {"number": 5, "key": "ai_scoring", "icon": "ti-brain"},
    {"number": 6, "key": "hitl_gate", "icon": "ti-shield-check"},
    {"number": 7, "key": "outreach_prep", "icon": "ti-mail-spark"},
    {"number": 8, "key": "crm_handover", "icon": "ti-building-skyscraper"},
)

CAMPAIGN_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "template_id": "construction_eg_odoo",
        "sector": "construction",
        "country": "EG",
        "cities": ["Cairo", "Giza", "New Cairo", "Alexandria"],
        "keywords": ["محاسب مقاولات", "مستخلصات", "حصر كميات", "برنامج ERP"],
        "excluded_signals": ["شركة برمجيات", "شريك أودو", "دليل شركات", "aqarmap"],
        "target_roles": ["CEO", "CFO", "Operations Manager", "Cost Controller", "IT Manager"],
        "intent_phrases": ["محتاجين برنامج حسابات مقاولات", "نبحث عن ERP", "ترشيح سيستم مستخلصات"],
        "required_signals": ["NO_ERP_DETECTED", "HIRING_ROLE", "EXPANSION_PROJECT", "SOCIAL_BUYING_INTENT"],
        "signal_logic": "OR",
        "discovery_sources": ["osm_overpass", "mena_portals", "brave", "serper"],
        "autonomy_mode": "copilot",
        "schedule_interval": "manual",
    },
    {
        "template_id": "real_estate_eg_sa",
        "sector": "real_estate",
        "country": "SA",
        "cities": ["Riyadh", "Jeddah", "Cairo", "New Cairo"],
        "keywords": ["تطوير عقاري", "إدارة أقساط", "شيكات عملاء", "ERP عقاري"],
        "excluded_signals": ["سمسار", "دليل عقارات", "aqarmap"],
        "target_roles": ["CEO", "CFO", "Sales Director", "Operations Manager"],
        "intent_phrases": ["برنامج إدارة أقساط عقارية", "نظام مبيعات مطور عقاري"],
        "required_signals": ["NO_ERP_DETECTED", "EXPANSION_PROJECT", "TENDER_OR_NEWS_SIGNAL"],
        "signal_logic": "OR",
        "discovery_sources": ["osm_overpass", "mena_portals", "brave", "serper"],
        "autonomy_mode": "hybrid",
        "schedule_interval": "weekly",
    },
    {
        "template_id": "car_rental_sandbox",
        "sector": "car_rental",
        "country": "EG",
        "cities": ["Cairo", "Riyadh", "Jeddah"],
        "keywords": ["تأجير سيارات", "إدارة أسطول", "صيانة مركبات", "برنامج تأجير"],
        "excluded_signals": ["شركة برمجيات", "معرض مستعمل"],
        "target_roles": ["CEO", "Operations Manager", "Fleet Manager"],
        "intent_phrases": ["برنامج تأجير سيارات", "نظام إدارة أسطول وصيانة"],
        "required_signals": ["NO_ERP_DETECTED", "LEGACY_ERP_OR_EXCEL", "EXPANSION_PROJECT"],
        "signal_logic": "OR",
        "discovery_sources": ["osm_overpass", "mena_portals"],
        "autonomy_mode": "sandbox",
        "schedule_interval": "manual",
    },
)

DEFAULT_SEQUENCE_STEPS: tuple[dict[str, Any], ...] = (
    {
        "step_number": 1,
        "delay_days": 0,
        "title_key": "ai_sales.seq_step_1",
        "subject_tpl": "فكرة عملية لإدارة مشاريع ومستخلصات {company_name}",
        "body_tpl": (
            "مرحباً فريق {company_name}، لاحظنا نشاطكم المميز في السوق، ونقدّم حلول Odoo 19 Enterprise "
            "لربط المستخلصات ومراكز التكلفة والفوترة الإلكترونية. هل يناسبكم اجتماع تعريفي مدته 15 دقيقة؟"
        ),
    },
    {
        "step_number": 2,
        "delay_days": 3,
        "title_key": "ai_sales.seq_step_2",
        "subject_tpl": "متابعة سريعة — تجربة مماثلة لشركات {sector}",
        "body_tpl": (
            "أهلاً مجدداً فريق {company_name}، خفّض عملاؤنا في نفس القطاع زمن مراجعة المستخلصات بنسبة 40% "
            "عبر Odoo 19. يسعدني إرسال ملخص عملي أو تحديد 10 دقائق للعرض."
        ),
    },
    {
        "step_number": 3,
        "delay_days": 7,
        "title_key": "ai_sales.seq_step_3",
        "subject_tpl": "هل الوقت غير مناسب حالياً لـ {company_name}؟",
        "body_tpl": (
            "مرحباً فريق {company_name}، أحترم وقتكم تماماً ولن أزعجكم برسائل إضافية. "
            "إذا كان تطوير نظام الـ ERP ضمن خطتكم للربع القادم أخبروني فقط لنرتب عرضاً في الوقت المناسب."
        ),
    },
)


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


@dataclass(slots=True)
class TechStackReport:
    domain: str
    technologies: list[str] = field(default_factory=list)
    detected_erp: str | None = None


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


def detect_tech_from_html(url_or_domain: str, html: str) -> TechStackReport:
    """Ported Wappalyzer-style ERP & tech-stack detector (pure HTML analysis)."""
    target = url_or_domain if "://" in url_or_domain else f"https://{url_or_domain}"
    domain = urlparse(target).netloc.lower()
    found: list[str] = []
    detected_erp: str | None = None
    for _key, (label, pattern) in ERP_SIGNATURES.items():
        if re.search(pattern, html, re.I):
            found.append(label)
            if detected_erp is None:
                detected_erp = label
    low = html.lower()
    for token, label in (
        ("wordpress", "WordPress"),
        ("wp-content", "WordPress"),
        ("/_next/static", "Next.js"),
        ("cdn.shopify.com", "Shopify"),
        ("woocommerce", "WooCommerce"),
    ):
        if token in low and label not in found:
            found.append(label)
    return TechStackReport(domain=domain, technologies=found, detected_erp=detected_erp)


async def import_icp_from_website(
    website_url: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    resolve_fn: ResolveFn | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """
    Website ICP Auto-Importer (`✨ استيراد من الموقع`):
    Fetches a company website using SSRF-safe validation and extracts suggested campaign ICP
    (sector, keywords, target roles, buying intent phrases, and tech stack).
    """
    clean_url = (website_url or "").strip()
    if not clean_url:
        return {"ok": False, "error": "empty_url"}
    if not clean_url.startswith(("http://", "https://")):
        clean_url = f"https://{clean_url}"
    domain = urlparse(clean_url).netloc.lower().removeprefix("www.")

    html = ""
    try:
        resp = await safe_fetch(
            clean_url,
            headers={"User-Agent": "AIFirstPlatform-ICPImporter/1.0"},
            timeout=timeout,
            transport=transport,
            resolve_fn=resolve_fn,
        )
        if resp.status_code < 400:
            html = resp.text[:40000]
    except SSRFBlockedError as exc:
        return {"ok": False, "error": "ssrf_blocked", "reason": exc.reason}
    except Exception as exc:  # noqa: BLE001
        logger.warning("import_icp_fetch_failed", url=clean_url, error=str(exc))
        html = ""

    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    page_title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else domain
    meta_match = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', html, re.I)
    meta_desc = meta_match.group(1).strip() if meta_match else ""
    corpus = f"{clean_url} {page_title} {meta_desc} {re.sub(r'<[^>]+>', ' ', html[:6000])}".lower()

    sector = "construction"
    if any(k in corpus for k in ("real estate", "property", "عقار", "تطوير عقاري", "أقساط")):
        sector = "real_estate"
    elif any(k in corpus for k in ("car rental", "fleet", "تأجير سيارات", "أسطول")):
        sector = "car_rental"
    elif any(k in corpus for k in ("manufacturing", "factory", "مصنع", "تصنيع", "خط إنتاج")):
        sector = "manufacturing"
    elif any(k in corpus for k in ("logistics", "shipping", "freight", "شحن", "لوجستيات")):
        sector = "logistics"
    elif any(k in corpus for k in ("hospital", "clinic", "medical", "مستشفى", "عيادة")):
        sector = "healthcare"

    tech = detect_tech_from_html(clean_url, html) if html else TechStackReport(domain=domain)
    sector_presets: dict[str, dict[str, Any]] = {
        "construction": {
            "keywords": ["محاسب مقاولات", "مستخلصات", "حصر كميات", "برنامج ERP مقاولات"],
            "intent_phrases": ["محتاجين برنامج حسابات مقاولات", "نبحث عن ERP", "ترشيح سيستم مستخلصات"],
            "target_roles": ["CEO", "CFO", "Operations Manager", "Cost Controller", "IT Manager"],
        },
        "real_estate": {
            "keywords": ["تطوير عقاري", "إدارة أقساط", "شيكات عملاء", "ERP عقاري"],
            "intent_phrases": ["نظام إدارة أقساط عقارية", "برنامج مبيعات مطور عقاري"],
            "target_roles": ["CEO", "CFO", "Sales Director", "Operations Manager"],
        },
        "car_rental": {
            "keywords": ["تأجير سيارات", "إدارة أسطول", "صيانة مركبات", "برنامج تأجير"],
            "intent_phrases": ["برنامج تأجير سيارات", "نظام متابعة صيانة الأسطول"],
            "target_roles": ["CEO", "Operations Manager", "Fleet Manager"],
        },
        "manufacturing": {
            "keywords": ["تصنيع", "أوامر إنتاج", "مراقبة مخزون", "ERP مصانع"],
            "intent_phrases": ["نبحث عن نظام MRP", "برنامج تكاليف تصنيع"],
            "target_roles": ["CEO", "CFO", "Plant Manager", "IT Manager"],
        },
    }
    preset = sector_presets.get(sector, sector_presets["construction"])
    return {
        "ok": True,
        "source_url": clean_url,
        "domain": domain,
        "page_title": page_title[:140],
        "meta_description": meta_desc[:240],
        "sector": sector,
        "country": "SA" if domain.endswith(".sa") else "EG",
        "cities": ["Riyadh", "Jeddah"] if domain.endswith(".sa") else ["Cairo", "New Cairo", "Giza"],
        "keywords": list(preset["keywords"]),
        "intent_phrases": list(preset["intent_phrases"]),
        "target_roles": list(preset["target_roles"]),
        "detected_erp": tech.detected_erp,
        "technologies": tech.technologies,
    }


def check_business_hours_window(
    now_utc: datetime | None = None,
    *,
    sending_days: tuple[int, ...] = DEFAULT_SENDING_DAYS,
    start_hour: int = 9,
    end_hour: int = 17,
    tz_name: str = "Africa/Cairo",
    override: bool = False,
) -> tuple[bool, str]:
    """MENA Sun-Thu 09:00-17:00 business-hours sending guard."""
    if override:
        return True, "override"
    dt_utc = now_utc or datetime.now(UTC)
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=UTC)
    try:
        tz: Any = ZoneInfo(tz_name or "Africa/Cairo")
    except Exception:
        tz = timezone_fallback(2)
    local_dt = dt_utc.astimezone(tz)
    if local_dt.weekday() not in sending_days:
        return False, f"outside_business_days:{local_dt.weekday()}"
    if not (start_hour <= local_dt.hour < end_hour):
        return False, f"outside_business_hours:{local_dt.strftime('%H:%M')}"
    return True, f"within_window:{local_dt.strftime('%H:%M')}"


def timezone_fallback(hours: int) -> Any:
    return UTC if hours == 0 else __import__("datetime").timezone(timedelta(hours=hours))


async def audit_domain_health(
    email_or_domain: str,
    *,
    dns_lookup_fn: Any | None = None,
) -> dict[str, Any]:
    """
    Lightweight domain deliverability posture checker (MX, SPF, DMARC, DKIM).
    Uses injected `dns_lookup_fn` in tests or optional `dnspython` / socket check in runtime.
    """
    raw = (email_or_domain or "").strip().lower()
    domain = raw.split("@", 1)[1] if "@" in raw else raw.removeprefix("https://").removeprefix("http://").split("/", 1)[0].removeprefix("www.")
    if not domain or "." not in domain:
        return {"domain": domain, "score": 0, "status": "critical", "mx_ok": False, "spf_ok": False, "dmarc_ok": False, "dkim_ok": False}

    async def _lookup(qname: str, rdtype: str) -> list[str]:
        if dns_lookup_fn is not None:
            return list(dns_lookup_fn(qname, rdtype))
        try:
            import dns.resolver  # type: ignore[import-not-found]

            def _sync() -> list[str]:
                answers = dns.resolver.resolve(qname, rdtype, lifetime=3.0)
                return [str(r.to_text()).strip('"').replace('" "', "") for r in answers]

            return await asyncio.to_thread(_sync)
        except Exception:
            if rdtype == "MX":
                try:
                    await asyncio.to_thread(socket.getaddrinfo, qname, 25)
                    return [qname]
                except Exception:
                    return []
            return []

    mx_records, txt_records, dmarc_records = await asyncio.gather(
        _lookup(domain, "MX"),
        _lookup(domain, "TXT"),
        _lookup(f"_dmarc.{domain}", "TXT"),
    )
    mx_ok = len(mx_records) > 0
    spf_record = next((r for r in txt_records if "v=spf1" in r.lower()), None)
    spf_ok = spf_record is not None
    dmarc_record = next((r for r in dmarc_records if "v=dmarc1" in r.lower()), None)
    dmarc_ok = dmarc_record is not None
    dkim_ok = False
    dkim_selector: str | None = None
    for sel in ("google", "default", "selector1", "selector2", "k1"):
        recs = await _lookup(f"{sel}._domainkey.{domain}", "TXT")
        if any("v=dkim1" in r.lower() or "p=" in r.lower() for r in recs):
            dkim_ok = True
            dkim_selector = sel
            break

    score = (25 if mx_ok else 0) + (30 if spf_ok else 0) + (30 if dmarc_ok else 0) + (15 if dkim_ok else 0)
    status = "ready" if score >= 75 else ("warning" if score >= 45 else "critical")
    return {
        "domain": domain,
        "score": score,
        "status": status,
        "mx_ok": mx_ok,
        "spf_ok": spf_ok,
        "spf_record": spf_record or "",
        "dmarc_ok": dmarc_ok,
        "dkim_ok": dkim_ok,
        "dkim_selector": dkim_selector or "",
    }
