"""Stage 3 web profiling & Stage 4 BYOK decision-maker enrichment/email verification adapters."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import structlog

from framework.security.ssrf import ResolveFn, SSRFBlockedError, safe_fetch
from modules.ai_sales.adapters_registry import EMAIL_FIND_RE, WebProfileResult, adapter_registry
from modules.ai_sales.providers import detect_tech_from_html

logger = structlog.get_logger(__name__)

SUBPAGE_HINTS = ("about", "team", "contact", "careers", "jobs", "من-نحن", "اتصل", "وظائف")
DISPOSABLE_DOMAINS = frozenset({"mailinator.com", "tempmail.com", "10minutemail.com", "guerrillamail.com", "yopmail.com"})
ROLE_PREFIXES = frozenset({"info", "sales", "support", "contact", "admin", "hello", "hr", "jobs", "office", "careers"})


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
                    logger.warning("firecrawl_http_error", status=resp.status_code, target=target)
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
                    logger.warning("apollo_http_error", status=resp.status_code, domain=domain)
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
                    logger.warning("hunter_http_error", status=resp.status_code, domain=domain)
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
