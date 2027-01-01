"""Website ICP auto-importer, Wappalyzer-style tech fingerprinting, business-hours & DNS health."""

from __future__ import annotations

import asyncio
import re
import socket
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
import structlog

from framework.security.ssrf import ResolveFn, SSRFBlockedError, safe_fetch
from modules.ai_sales.providers_catalog import DEFAULT_SENDING_DAYS, ERP_SIGNATURES

logger = structlog.get_logger(__name__)


@dataclass(slots=True)
class TechStackReport:
    domain: str
    technologies: list[str] = field(default_factory=list)
    detected_erp: str | None = None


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
    """Website ICP Auto-Importer: fetches website with SSRF checks and suggests campaign ICP."""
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


def timezone_fallback(hours: int) -> Any:
    return UTC if hours == 0 else timezone(timedelta(hours=hours))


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


def compute_effective_daily_cap(
    *,
    base_cap: int,
    warmup_daily_increment: int = 0,
    warmup_started_at: datetime | None = None,
    now_utc: datetime | None = None,
) -> int:
    """Compute effective daily email cap with optional gradual warmup ramp.

    When `warmup_daily_increment <= 0`, warmup is disabled and `base_cap` applies.
    When `warmup_daily_increment > 0`, Day 1 cap = `warmup_daily_increment`, Day 2 = `2 * increment`,
    capped at `base_cap`.
    """
    cap = max(1, int(base_cap or 20))
    inc = int(warmup_daily_increment or 0)
    if inc <= 0:
        return cap
    now = now_utc or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    if warmup_started_at is None:
        days_active = 1
    else:
        started = warmup_started_at if warmup_started_at.tzinfo else warmup_started_at.replace(tzinfo=UTC)
        delta_days = int((now - started).total_seconds() // 86400)
        days_active = max(1, delta_days + 1)
    return min(cap, max(1, inc * days_active))


async def audit_domain_health(
    email_or_domain: str,
    *,
    dns_lookup_fn: Any | None = None,
) -> dict[str, Any]:
    """Lightweight domain deliverability posture checker (MX, SPF, DMARC, DKIM)."""
    raw = (email_or_domain or "").strip().lower()
    domain = (
        raw.split("@", 1)[1]
        if "@" in raw
        else raw.removeprefix("https://").removeprefix("http://").split("/", 1)[0].removeprefix("www.")
    )
    if not domain or "." not in domain:
        return {
            "domain": domain,
            "score": 0,
            "status": "critical",
            "mx_ok": False,
            "spf_ok": False,
            "dmarc_ok": False,
            "dkim_ok": False,
        }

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


__all__ = [
    "TechStackReport",
    "audit_domain_health",
    "check_business_hours_window",
    "compute_effective_daily_cap",
    "detect_tech_from_html",
    "import_icp_from_website",
    "timezone_fallback",
]
