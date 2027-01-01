"""Odoo-style per-tenant Feature Flags, Pluggable Adapter Switchboard & Encrypted Vault Keys Service."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService
from framework.security.ssrf import ResolveFn, SSRFBlockedError, safe_fetch
from modules.ai_sales.adapters import adapter_registry
from modules.ai_sales.models import SalesTenantSettings

DEFAULT_FEATURE_FLAGS: dict[str, Any] = {
    "feat_deep_web_profiling": True,
    "feat_paid_discovery_waterfall": True,
    "feat_firecrawl_js_scraper": False,
    "feat_byok_contact_enrichment": False,
    "feat_mx_email_verification": True,
    "feat_autonomy_mode": "copilot",
    "feat_channel_email": True,
    "feat_channel_linkedin": True,
    "feat_channel_whatsapp": False,
    "feat_odoo19_crm_sync": True,
    "feat_background_scheduler": True,
}

BOOL_FEATURE_FLAG_KEYS: tuple[str, ...] = (
    "feat_deep_web_profiling",
    "feat_paid_discovery_waterfall",
    "feat_firecrawl_js_scraper",
    "feat_byok_contact_enrichment",
    "feat_mx_email_verification",
    "feat_channel_email",
    "feat_channel_linkedin",
    "feat_channel_whatsapp",
    "feat_odoo19_crm_sync",
    "feat_background_scheduler",
)

PROVIDER_SECRET_FIELDS: tuple[tuple[str, str], ...] = (
    ("brave_api_key", "BRAVE_API_KEY"),
    ("serper_api_key", "SERPER_API_KEY"),
    ("google_places_api_key", "GOOGLE_PLACES_API_KEY"),
    ("apify_api_token", "APIFY_API_TOKEN"),
    ("meta_access_token", "META_ACCESS_TOKEN"),
    ("firecrawl_api_key", "FIRECRAWL_API_KEY"),
    ("apollo_api_key", "APOLLO_API_KEY"),
    ("hunter_api_key", "HUNTER_API_KEY"),
    ("hubspot_access_token", "HUBSPOT_ACCESS_TOKEN"),
    ("gemini_api_key", "GEMINI_API_KEY"),
    ("llm_default_model", "LLM_DEFAULT_MODEL"),
    ("embedding_model", "EMBEDDING_MODEL"),
    ("osm_overpass_endpoint", "OSM_OVERPASS_ENDPOINT"),
    ("mena_portals_feed_url", "MENA_PORTALS_FEED_URL"),
    ("crawl4ai_token", "CRAWL4AI_TOKEN"),
    ("reacher_url", "REACHER_URL"),
    ("linkedin_token", "LINKEDIN_TOKEN"),
    ("whatsapp_token", "WHATSAPP_TOKEN"),
    ("whatsapp_phone_number_id", "WHATSAPP_PHONE_NUMBER_ID"),
    ("whatsapp_verify_token", "WHATSAPP_VERIFY_TOKEN"),
    ("whatsapp_app_secret", "WHATSAPP_APP_SECRET"),
    ("local_workspace_note", "LOCAL_WORKSPACE_NOTE"),
    ("smtp_host", "SMTP_HOST"),
    ("smtp_user", "SMTP_USER"),
    ("smtp_password", "SMTP_PASSWORD"),
    ("smtp_from_email", "SMTP_FROM_EMAIL"),
    ("imap_password", "IMAP_PASSWORD"),
    ("telegram_bot_token", "TELEGRAM_BOT_TOKEN"),
)

DEFAULT_ALERT_SETTINGS: dict[str, Any] = {
    "telegram_chat_id": "",
    "generic_webhook_url": "",
    "alert_on_stage6_hitl": True,
    "alert_on_hot_reply": True,
    "alert_on_bounce_pause": True,
    "bounce_rate_pause_pct": 5.0,
    "override_business_hours": False,
}

DEFAULT_WORKFLOW_CONFIG: dict[str, Any] = {
    "max_companies": 5,
    "apify_actor_id": "compass~google-maps-extractor",
    "scraper_provider": "crawl4ai",
    "max_subpages": 2,
    "enable_wappalyzer": True,
    "enrichment_providers": ["website_published"],
    "email_verifier": "reacher_email",
    "zero_fabrication": True,
    "llm_model": "gemini/gemini-2.5-flash",
    "min_score_threshold": 40,
    "hybrid_auto_approve_score": 80,
    "outreach_channel": "email",
    "outreach_dry_run": True,
    "use_arabic_rag": True,
    "auto_enroll_sequence": True,
    "crm_provider": "odoo19_enterprise",
    "create_inbox_handover": True,
}


ADAPTER_UI_META: dict[str, dict[str, str]] = {
    "osm_overpass": {"category_label": "Business Maps ($0 Open Data)", "cost_hint": "$0 (ODbL مجاني)", "desc_key": "ai_sales.desc_osm_overpass"},
    "mena_portals": {"category_label": "Jobs / Tenders / News", "cost_hint": "$0 (Public RSS)", "desc_key": "ai_sales.desc_mena_portals"},
    "google_places": {"category_label": "Official Maps & Places API", "cost_hint": "Google Cloud Billing", "desc_key": "ai_sales.desc_google_places"},
    "brave": {"category_label": "Paid Search API", "cost_hint": "~$0.003 / query", "desc_key": "ai_sales.desc_brave"},
    "serper": {"category_label": "Paid Search API", "cost_hint": "~$0.001 / query", "desc_key": "ai_sales.desc_serper"},
    "apify": {"category_label": "Actors Extraction (Maps/Web)", "cost_hint": "Apify Credits", "desc_key": "ai_sales.desc_apify"},
    "meta_ads_official": {"category_label": "Social Listening (Official)", "cost_hint": "$0 (Meta Graph API)", "desc_key": "ai_sales.desc_meta_ads"},
    "social_indexed": {"category_label": "Social Listening (Zero Scraping)", "cost_hint": "Via Search API", "desc_key": "ai_sales.desc_social_indexed"},
    "crawl4ai": {"category_label": "Polite Web Crawling", "cost_hint": "$0 (Local + 304)", "desc_key": "ai_sales.desc_crawl4ai"},
    "firecrawl": {"category_label": "JavaScript Web Scraping", "cost_hint": "Firecrawl Credits", "desc_key": "ai_sales.desc_firecrawl"},
    "apollo": {"category_label": "Enrichment (Optional BYOK)", "cost_hint": "BYOK Plan", "desc_key": "ai_sales.desc_apollo"},
    "hunter": {"category_label": "Enrichment (Optional BYOK)", "cost_hint": "BYOK Plan", "desc_key": "ai_sales.desc_hunter"},
    "reacher_email": {"category_label": "Email Verification (MX/SMTP)", "cost_hint": "$0 / Reacher", "desc_key": "ai_sales.desc_reacher"},
    "gemini_llm": {"category_label": "AI Engine (LiteLLM / Gemini)", "cost_hint": "Gemini API Key", "desc_key": "ai_sales.desc_gemini_llm"},
    "email_1to1": {"category_label": "1:1 Email Channel (SMTP)", "cost_hint": "$0 / SMTP", "desc_key": "ai_sales.desc_email_1to1"},
    "linkedin_assisted": {"category_label": "Assisted Social Queue", "cost_hint": "$0 (Human-Safe)", "desc_key": "ai_sales.desc_linkedin"},
    "whatsapp_optin": {"category_label": "WhatsApp Opt-In (PDPL)", "cost_hint": "Business Cloud", "desc_key": "ai_sales.desc_whatsapp"},
    "odoo19_enterprise": {"category_label": "Enterprise CRM (/json/2)", "cost_hint": "Live Odoo 19", "desc_key": "ai_sales.desc_odoo19"},
    "hubspot": {"category_label": "Swappable CRM", "cost_hint": "HubSpot Token", "desc_key": "ai_sales.desc_hubspot"},
    "local_only": {"category_label": "Local Kanban & Inbox", "cost_hint": "$0 Local", "desc_key": "ai_sales.desc_local_only"},
}


class AISalesSettingsService:
    """Manages per-tenant feature flags, tool enable/disable switchboard, and MultiFernet Vault keys."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def load_provider_secrets(self, org_id: UUID, auth_service: AuthService | None) -> dict[str, str]:
        """Database-first encrypted MultiFernet Vault lookup (`tenant_secrets` table, zero hardcoded keys)."""
        resolved: dict[str, str] = {k: "" for k, _ in PROVIDER_SECRET_FIELDS}
        if auth_service is not None:
            for ns, key in (("ai_sales", "search"), ("ai_sales", "providers")):
                try:
                    sec = await auth_service.get_secret(org_id=org_id, namespace=ns, secret_key=key)
                    for field_name, _ in PROVIDER_SECRET_FIELDS:
                        val = str(sec.get(field_name) or "").strip()
                        if val:
                            resolved[field_name] = val
                except AppError:
                    pass
        # Optional env fallback ONLY if nothing saved in DB yet
        for field_name, env_k in PROVIDER_SECRET_FIELDS:
            if not resolved[field_name]:
                resolved[field_name] = os.environ.get(env_k, "").strip()
        return resolved

    async def load_odoo_meta(self, org_id: UUID, auth_service: AuthService | None) -> dict[str, Any]:
        """Database-first Odoo 19 Vault metadata (`tenant_secrets`, namespace='odoo')."""
        base_url = ""
        database = ""
        username = ""
        has_api_key = False
        if auth_service is not None:
            try:
                sec = await auth_service.get_secret(org_id=org_id, namespace="odoo", secret_key="connection")
                base_url = str(sec.get("base_url") or "").strip()
                database = str(sec.get("database") or "").strip()
                username = str(sec.get("username") or "").strip()
                has_api_key = bool(str(sec.get("api_key") or "").strip())
            except AppError:
                pass
        if not base_url:
            base_url = os.environ.get("ODOO_URL", "").strip()
        if not database:
            database = os.environ.get("ODOO_DB", "").strip()
        if not username:
            username = os.environ.get("ODOO_USERNAME", "").strip()
        if not has_api_key:
            has_api_key = bool(os.environ.get("ODOO_API_KEY", "").strip())
        return {
            "base_url": base_url,
            "database": database,
            "username": username,
            "has_api_key": has_api_key,
            "ready": bool(base_url and database and has_api_key),
        }

    async def get_settings(self, org_id: UUID, auth_service: AuthService | None = None) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (await session.execute(select(SalesTenantSettings).limit(1))).scalar_one_or_none()

        flags = {**DEFAULT_FEATURE_FLAGS, **(dict(row.feature_flags_json) if row and row.feature_flags_json else {})}
        disabled = set(row.disabled_adapters_json or []) if row else set()
        secrets = await self.load_provider_secrets(org_id, auth_service)
        odoo_meta = await self.load_odoo_meta(org_id, auth_service)

        adapters_info: list[dict[str, Any]] = []
        for spec in adapter_registry.list_all():
            flag_ok = True if not spec.feature_flag else bool(flags.get(spec.feature_flag, True))
            enabled = (spec.id not in disabled) and flag_ok
            if spec.tier == "free":
                has_key = True
            elif spec.id == "social_indexed":
                has_key = bool(secrets.get("brave_api_key") or secrets.get("serper_api_key"))
            elif spec.secret_field == "odoo_connection":
                has_key = bool(odoo_meta["ready"])
            elif spec.secret_field:
                has_key = bool(secrets.get(spec.secret_field))
            else:
                has_key = True

            meta = ADAPTER_UI_META.get(spec.id, {})
            adapters_info.append(
                {
                    "id": spec.id,
                    "stage": spec.stage,
                    "category": spec.category,
                    "category_label": meta.get("category_label", spec.category),
                    "cost_hint": meta.get("cost_hint", spec.tier),
                    "desc_key": meta.get("desc_key", spec.label_key),
                    "label_key": spec.label_key,
                    "secret_field": spec.secret_field,
                    "tier": spec.tier,
                    "feature_flag": spec.feature_flag,
                    "enabled": enabled,
                    "explicitly_disabled": spec.id in disabled,
                    "has_key": has_key,
                    "ready": enabled and has_key,
                }
            )

        return {
            "flags": flags,
            "disabled_adapters": sorted(disabled),
            "adapters": adapters_info,
            "daily_email_cap": int(row.daily_email_cap) if row else 20,
            "warmup_daily_increment": int(row.warmup_daily_increment or 0) if row else 0,
            "warmup_started_at": row.warmup_started_at.isoformat() if row and row.warmup_started_at else "",
            "email_dry_run": bool(row.email_dry_run) if row else True,
            "timezone_name": row.timezone_name if row else "Africa/Cairo",
            "sending_start_hour": int(row.sending_start_hour) if row else 9,
            "sending_end_hour": int(row.sending_end_hour) if row else 17,
            "smtp_port": int(row.smtp_port) if row else 587,
            "imap_host": row.imap_host if row else "",
            "imap_port": int(row.imap_port) if row else 993,
            "imap_user": row.imap_user if row else "",
            "company_profile": dict(row.company_profile_json or {}) if row else {},
            "alerts": {**DEFAULT_ALERT_SETTINGS, **(dict(row.alert_settings_json or {}) if row else {})},
            "configured_keys": {k: bool(secrets.get(k)) for k, _ in PROVIDER_SECRET_FIELDS},
            "smtp_host": secrets.get("smtp_host", ""),
            "smtp_user": secrets.get("smtp_user", ""),
            "smtp_from_email": secrets.get("smtp_from_email", ""),
            "odoo": odoo_meta,
        }

    @staticmethod
    def _apply_row_updates(row: SalesTenantSettings, updates: dict[str, Any]) -> None:
        if updates.get("flags") is not None:
            row.feature_flags_json = {**DEFAULT_FEATURE_FLAGS, **dict(row.feature_flags_json or {}), **updates["flags"]}
        if updates.get("disabled_adapters") is not None:
            row.disabled_adapters_json = sorted(
                {a.strip() for a in updates["disabled_adapters"] if a.strip() and adapter_registry.get(a.strip())}
            )
        bounds = {
            "daily_email_cap": (1, 500),
            "warmup_daily_increment": (0, 100),
            "sending_start_hour": (0, 23),
            "sending_end_hour": (1, 24),
            "smtp_port": (1, 65535),
            "imap_port": (1, 65535),
        }
        for key, (lo, hi) in bounds.items():
            if updates.get(key) is not None:
                setattr(row, key, max(lo, min(int(updates[key]), hi)))
        if updates.get("warmup_daily_increment") is not None:
            inc_val = max(0, min(int(updates["warmup_daily_increment"]), 100))
            if inc_val > 0 and row.warmup_started_at is None:
                row.warmup_started_at = datetime.now(UTC)
            elif inc_val == 0:
                row.warmup_started_at = None
        if updates.get("email_dry_run") is not None:
            row.email_dry_run = bool(updates["email_dry_run"])
        if updates.get("timezone_name") is not None:
            row.timezone_name = str(updates["timezone_name"]).strip() or "Africa/Cairo"
        for str_key in ("imap_host", "imap_user"):
            if updates.get(str_key) is not None:
                setattr(row, str_key, str(updates[str_key]).strip()[:180])
        if updates.get("company_profile") is not None:
            row.company_profile_json = {**dict(row.company_profile_json or {}), **updates["company_profile"]}
        if updates.get("alert_settings") is not None:
            row.alert_settings_json = {
                **DEFAULT_ALERT_SETTINGS,
                **dict(row.alert_settings_json or {}),
                **updates["alert_settings"],
            }

    @staticmethod
    async def _merge_vault_secret(
        *,
        actor: OrgContext,
        auth_service: AuthService,
        namespace: str,
        secret_key: str,
        incoming: dict[str, str] | None,
    ) -> None:
        if not incoming or not any((v or "").strip() for v in incoming.values()):
            return
        existing: dict[str, Any] = {}
        try:
            existing = await auth_service.get_secret(org_id=actor.org_id, namespace=namespace, secret_key=secret_key)
        except AppError:
            existing = {}
        for k, v in incoming.items():
            val = (v or "").strip()
            if val:
                existing[k] = val
        await auth_service.put_secret(actor=actor, namespace=namespace, secret_key=secret_key, value=existing)

    async def save_settings(
        self,
        *,
        actor: OrgContext,
        auth_service: AuthService,
        flags: dict[str, Any] | None = None,
        disabled_adapters: list[str] | None = None,
        daily_email_cap: int | None = None,
        warmup_daily_increment: int | None = None,
        email_dry_run: bool | None = None,
        timezone_name: str | None = None,
        sending_start_hour: int | None = None,
        sending_end_hour: int | None = None,
        smtp_port: int | None = None,
        imap_host: str | None = None,
        imap_port: int | None = None,
        imap_user: str | None = None,
        company_profile: dict[str, Any] | None = None,
        alert_settings: dict[str, Any] | None = None,
        provider_keys: dict[str, str] | None = None,
        odoo_vals: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {
            "flags": flags,
            "disabled_adapters": disabled_adapters,
            "daily_email_cap": daily_email_cap,
            "warmup_daily_increment": warmup_daily_increment,
            "email_dry_run": email_dry_run,
            "timezone_name": timezone_name,
            "sending_start_hour": sending_start_hour,
            "sending_end_hour": sending_end_hour,
            "smtp_port": smtp_port,
            "imap_host": imap_host,
            "imap_port": imap_port,
            "imap_user": imap_user,
            "company_profile": company_profile,
            "alert_settings": alert_settings,
        }
        async with tenant_transaction(actor.org_id, self._sf) as session:
            row = (await session.execute(select(SalesTenantSettings).limit(1))).scalar_one_or_none()
            if row is None:
                row = SalesTenantSettings(org_id=actor.org_id, feature_flags_json=dict(DEFAULT_FEATURE_FLAGS))
                session.add(row)
            self._apply_row_updates(row, updates)

        await self._merge_vault_secret(
            actor=actor, auth_service=auth_service, namespace="ai_sales", secret_key="providers", incoming=provider_keys
        )
        await self._merge_vault_secret(
            actor=actor, auth_service=auth_service, namespace="odoo", secret_key="connection", incoming=odoo_vals
        )
        return await self.get_settings(actor.org_id, auth_service)

    async def test_adapter_live(
        self,
        *,
        org_id: UUID,
        adapter_id: str,
        auth_service: AuthService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolve_fn: ResolveFn | None = None,
    ) -> dict[str, Any]:
        """Runs a fast, safe diagnostic probe for any registered adapter and returns structured Wizard results."""
        t0 = time.monotonic()
        spec = adapter_registry.get(adapter_id)
        if spec is None:
            return {"ok": False, "adapter_id": adapter_id, "status": "unknown", "latency_ms": 0, "detail": "Unknown adapter"}

        cfg = await self.get_settings(org_id, auth_service)
        info = next((a for a in cfg["adapters"] if a["id"] == adapter_id), None)
        if info is None:
            return {"ok": False, "adapter_id": adapter_id, "status": "unknown", "latency_ms": 0, "detail": "Not registered"}

        if not info["enabled"]:
            return {
                "ok": False,
                "adapter_id": adapter_id,
                "status": "disabled",
                "latency_ms": 1,
                "detail": "Adapter is currently disabled in tenant feature flags / switchboard.",
            }
        if not info["has_key"]:
            return {
                "ok": False,
                "adapter_id": adapter_id,
                "status": "missing_key",
                "latency_ms": 1,
                "detail": f"Missing encrypted secret in PostgreSQL Vault (field: {spec.secret_field}).",
            }

        secrets = await self.load_provider_secrets(org_id, auth_service)
        live_probe = await self._probe_live_http(
            adapter_id, cfg=cfg, secrets=secrets, transport=transport, resolve_fn=resolve_fn, t0=t0
        )
        if live_probe is not None:
            return live_probe

        ms = max(1, int((time.monotonic() - t0) * 1000))
        vault_note = "Free open source ($0)" if spec.tier == "free" else f"Encrypted key verified in DB Vault ({spec.secret_field})"
        return {
            "ok": True,
            "adapter_id": adapter_id,
            "status": "ready",
            "latency_ms": ms,
            "detail": f"{adapter_id} is enabled and ready — {vault_note}.",
        }

    @staticmethod
    async def _probe_live_http(
        adapter_id: str,
        *,
        cfg: dict[str, Any],
        secrets: dict[str, str],
        transport: httpx.AsyncBaseTransport | None,
        resolve_fn: ResolveFn | None = None,
        t0: float,
    ) -> dict[str, Any] | None:
        async def _ms() -> int:
            return max(1, int((time.monotonic() - t0) * 1000))

        try:
            if adapter_id == "odoo19_enterprise":
                base = str(cfg["odoo"]["base_url"]).rstrip("/")
                resp = await safe_fetch(
                    f"{base}/web/health",
                    timeout=7.0,
                    transport=transport,
                    resolve_fn=resolve_fn,
                )
                ok = resp.status_code < 500
                return {"ok": ok, "adapter_id": adapter_id, "status": "connected" if ok else "unreachable", "latency_ms": await _ms(), "detail": f"Odoo 19 ({base}) HTTP {resp.status_code} (DB: {cfg['odoo']['database']})."}
            async with httpx.AsyncClient(transport=transport, timeout=7.0) as client:
                if adapter_id == "serper":
                    resp = await client.post(
                        "https://google.serper.dev/search",
                        headers={"X-API-KEY": secrets.get("serper_api_key", ""), "Content-Type": "application/json"},
                        json={"q": "construction egypt", "gl": "eg", "num": 1},
                    )
                    ok = resp.status_code == 200
                    cnt = len(resp.json().get("organic", [])) if ok else 0
                    return {"ok": ok, "adapter_id": adapter_id, "status": "connected" if ok else f"http_{resp.status_code}", "latency_ms": await _ms(), "detail": f"Serper Google API HTTP {resp.status_code} ({cnt} live result)."}
                if adapter_id == "google_places":
                    resp = await client.post(
                        "https://places.googleapis.com/v1/places:searchText",
                        headers={"X-Goog-Api-Key": secrets.get("google_places_api_key", ""), "X-Goog-FieldMask": "places.displayName", "Content-Type": "application/json"},
                        json={"textQuery": "construction company Cairo", "maxResultCount": 1},
                    )
                    ok = resp.status_code == 200
                    cnt = len(resp.json().get("places", [])) if ok else 0
                    return {"ok": ok, "adapter_id": adapter_id, "status": "connected" if ok else f"http_{resp.status_code}", "latency_ms": await _ms(), "detail": f"Google Places API (New) HTTP {resp.status_code} ({cnt} live place)."}
                if adapter_id == "osm_overpass":
                    resp = await client.get(
                        "https://overpass-api.de/api/status",
                        headers={"User-Agent": "AIFirstPlatform-Discovery/1.0", "Accept": "text/plain, */*"},
                    )
                    ok = resp.status_code == 200
                    return {"ok": ok, "adapter_id": adapter_id, "status": "connected" if ok else f"http_{resp.status_code}", "latency_ms": await _ms(), "detail": f"OpenStreetMap Overpass status HTTP {resp.status_code}."}
                if adapter_id == "firecrawl":
                    resp = await client.post(
                        "https://api.firecrawl.dev/v2/scrape",
                        headers={"Authorization": f"Bearer {secrets.get('firecrawl_api_key', '')}", "Content-Type": "application/json"},
                        json={"url": "https://example.com", "formats": ["markdown"]},
                    )
                    ok = resp.status_code == 200
                    return {"ok": ok, "adapter_id": adapter_id, "status": "connected" if ok else f"http_{resp.status_code}", "latency_ms": await _ms(), "detail": f"Firecrawl API v2 HTTP {resp.status_code}."}
        except SSRFBlockedError as exc:
            return {"ok": False, "adapter_id": adapter_id, "status": "ssrf_blocked", "latency_ms": await _ms(), "detail": f"Blocked by SSRF guard: {exc.reason}"}
        except Exception as exc:
            return {"ok": False, "adapter_id": adapter_id, "status": "unreachable", "latency_ms": await _ms(), "detail": f"Live probe failed: {exc}"}
        return None
