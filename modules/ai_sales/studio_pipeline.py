"""8-Stage Workflow Pipeline execution mixin (Live Search Waterfall, Web Profiling, DM Enrichment & Telemetry)."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService
from framework.security.ssrf import SSRFBlockedError
from modules.ai_sales.adapters import (
    ApifyActorProvider,
    BYOKApolloProvider,
    BYOKHunterProvider,
    FirecrawlJSProfilerAdapter,
    GooglePlacesProvider,
    IndexedSocialIntentProvider,
    MetaAdLibraryProvider,
    PoliteWebProfilerAdapter,
    ReacherEmailVerifier,
)
from modules.ai_sales.engine import detect_buying_signals, generate_icp_queries
from modules.ai_sales.models import SalesCampaign, SalesLead, SalesWorkflowRun
from modules.ai_sales.providers import (
    WORKFLOW_STAGES_META,
    BraveSearchProvider,
    LiveSearchResult,
    MenaPortalsRssProvider,
    OpenStreetMapOverpassProvider,
    SerperSearchProvider,
)
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import DEFAULT_WORKFLOW_CONFIG, AISalesSettingsService

logger = structlog.get_logger(__name__)


class AISalesStudioPipelineMixin:
    """Mixin executing live discovery, web profiling, DM enrichment & honest workflow run telemetry."""

    _sf: async_sessionmaker[AsyncSession]
    _base: AISalesService

    if TYPE_CHECKING:
        async def _resolve_search_keys(self, org_id: UUID, auth_service: AuthService | None) -> dict[str, str]: ...

    async def _run_live_search_waterfall(
        self,
        *,
        sources: list[str],
        query: str,
        sector: str,
        country: str,
        cities: list[str],
        keys: dict[str, str],
        disabled_adapters: set[str] | None = None,
        apify_actor_id: str = "compass~google-maps-extractor",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> tuple[list[LiveSearchResult], list[str]]:
        """Execute enabled open sources first ($0), then keyed APIs while respecting tenant disabled adapters."""
        found: list[LiveSearchResult] = []
        used: list[str] = []
        seen_domains: set[str] = set()
        off = disabled_adapters or set()

        def _active(pid: str) -> bool:
            return pid in sources and pid not in off

        def _append_unique(items: list[LiveSearchResult], provider_id: str) -> None:
            if items and provider_id not in used:
                used.append(provider_id)
            for item in items:
                key = (item.domain or item.company_name).lower()
                if key and key not in seen_domains:
                    seen_domains.add(key)
                    found.append(item)

        if _active("osm_overpass"):
            osm = OpenStreetMapOverpassProvider(transport=transport)
            _append_unique(await osm.search(sector=sector, country=country, cities=cities, limit=4), "osm_overpass")
        if _active("mena_portals"):
            rss = MenaPortalsRssProvider(transport=transport)
            _append_unique(await rss.search(query, country=country, limit=3), "mena_portals")
        if _active("google_places") and keys.get("google_places_api_key"):
            gp = GooglePlacesProvider(api_key=keys["google_places_api_key"], transport=transport)
            _append_unique(await gp.search(query, country=country, limit=4), "google_places")
        if _active("brave") and keys.get("brave_api_key"):
            brave = BraveSearchProvider(api_key=keys["brave_api_key"], transport=transport)
            _append_unique(await brave.search(query, country=country, limit=4), "brave")
        if _active("serper") and keys.get("serper_api_key"):
            serper = SerperSearchProvider(api_key=keys["serper_api_key"], transport=transport)
            _append_unique(await serper.search(query, country=country, limit=4), "serper")
        if _active("apify") and keys.get("apify_api_token"):
            apify = ApifyActorProvider(api_token=keys["apify_api_token"], actor_id=apify_actor_id, transport=transport)
            _append_unique(await apify.search(query, country=country, limit=4), "apify")
        if _active("meta_ads_official") and keys.get("meta_access_token"):
            meta = MetaAdLibraryProvider(access_token=keys["meta_access_token"], transport=transport)
            _append_unique(await meta.search(query, country=country, limit=4), "meta_ads_official")
        if _active("social_indexed") and (keys.get("brave_api_key") or keys.get("serper_api_key")):
            soc = IndexedSocialIntentProvider(
                brave_api_key=keys.get("brave_api_key", ""),
                serper_api_key=keys.get("serper_api_key", ""),
                transport=transport,
            )
            _append_unique(await soc.search(query, country=country, limit=3), "social_indexed")
        return found, used

    async def _profile_single_lead(
        self,
        *,
        actor: OrgContext,
        lead: dict[str, Any],
        use_firecrawl: bool,
        max_sub: int,
        secrets: dict[str, str],
        transport: httpx.AsyncBaseTransport | None,
    ) -> tuple[str | None, list[str], bool]:
        domain = str(lead.get("domain") or "").strip().lower()
        if not domain or domain.endswith((".local", ".example.com")):
            return None, [], False
        try:
            if use_firecrawl:
                prof = await FirecrawlJSProfilerAdapter(
                    api_key=secrets.get("firecrawl_api_key", ""), transport=transport
                ).profile_company(f"https://{domain}")
                tool_id = "firecrawl"
            else:
                prof = await PoliteWebProfilerAdapter(transport=transport).profile_company(
                    f"https://{domain}", max_subpages=max_sub
                )
                tool_id = "crawl4ai_local"
        except SSRFBlockedError as exc:
            logger.warning("stage3_ssrf_blocked", domain=domain, reason=exc.reason)
            return None, [], False
        except Exception as exc:  # noqa: BLE001
            logger.warning("stage3_profile_error", domain=domain, error=str(exc))
            return None, [], False

        if not prof.pages_visited and not prof.combined_text and not prof.discovered_emails:
            return tool_id, [], False

        new_sigs = detect_buying_signals(
            domain=domain,
            text=prof.combined_text,
            current_erp=prof.detected_erp or str(lead.get("current_erp") or ""),
        )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            row = (
                await session.execute(select(SalesLead).where(SalesLead.id == UUID(lead["id"])))
            ).scalar_one_or_none()
            if row is not None:
                if prof.detected_erp:
                    row.current_erp = prof.detected_erp
                existing = list(row.signals_json or [])
                seen_codes = {str(s.get("code")) for s in existing if isinstance(s, dict)}
                existing.extend(sig for sig in new_sigs if sig.get("code") not in seen_codes)
                row.signals_json = existing
                if row.stage == "discovered":
                    row.stage = "enriched"
        return tool_id, list(prof.discovered_emails), True

    async def _run_stage3_web_profiling(
        self,
        *,
        actor: OrgContext,
        leads: list[dict[str, Any]],
        wf_cfg: dict[str, Any],
        tenant_cfg: dict[str, Any],
        disabled_adapters: set[str],
        secrets: dict[str, str],
        transport: httpx.AsyncBaseTransport | None,
    ) -> tuple[str, int, list[str], dict[str, list[str]], int]:
        """Stage 3: Deep web profiling via Firecrawl or PoliteWebProfiler with SSRF guard."""
        t0 = time.monotonic()
        if not tenant_cfg["flags"].get("feat_deep_web_profiling", True):
            return "skipped", 0, [], {}, 0

        scraper_choice = str(wf_cfg.get("scraper_provider") or "crawl4ai_local")
        use_firecrawl = (
            scraper_choice == "firecrawl"
            and "firecrawl" not in disabled_adapters
            and bool(secrets.get("firecrawl_api_key"))
        )
        if not use_firecrawl and "crawl4ai_local" in disabled_adapters:
            return "skipped", 0, [], {}, 0

        max_sub = max(1, min(int(wf_cfg.get("max_subpages") or 2), 4))
        discovered_emails: dict[str, list[str]] = {}
        tools_used: list[str] = []
        profiled_count = 0

        for lead in leads:
            tool_id, emails, ok = await self._profile_single_lead(
                actor=actor,
                lead=lead,
                use_firecrawl=use_firecrawl,
                max_sub=max_sub,
                secrets=secrets,
                transport=transport,
            )
            if tool_id and tool_id not in tools_used:
                tools_used.append(tool_id)
            if ok:
                profiled_count += 1
                if emails:
                    discovered_emails[lead["id"]] = emails

        elapsed = max(1, int((time.monotonic() - t0) * 1000))
        return "completed", profiled_count, tools_used, discovered_emails, elapsed

    async def _collect_dm_candidates(
        self,
        *,
        lead: dict[str, Any],
        website_emails: list[str],
        use_website: bool,
        use_apollo: bool,
        use_hunter: bool,
        secrets: dict[str, str],
        target_roles: list[str],
        transport: httpx.AsyncBaseTransport | None,
        tools_used: list[str],
    ) -> list[dict[str, str]]:
        domain = str(lead.get("domain") or "").strip().lower()
        candidates: list[dict[str, str]] = []
        if use_website and website_emails:
            if "website_published" not in tools_used:
                tools_used.append("website_published")
            for em in website_emails[:2]:
                local = em.split("@", 1)[0]
                role_guess = "CFO" if "cfo" in local or "fin" in local else ("CEO" if "ceo" in local else "Executive")
                candidates.append(
                    {"full_name": local.replace(".", " ").title(), "job_title": role_guess, "official_email": em}
                )
        if use_apollo and domain:
            try:
                hits = await BYOKApolloProvider(
                    api_key=secrets.get("apollo_api_key", ""), transport=transport
                ).find_decision_makers(domain, target_roles=target_roles, limit=2)
                if hits and "apollo_byok" not in tools_used:
                    tools_used.append("apollo_byok")
                candidates.extend(hits)
            except Exception as exc:  # noqa: BLE001
                logger.warning("stage4_apollo_error", domain=domain, error=str(exc))
        if use_hunter and domain:
            try:
                hits = await BYOKHunterProvider(
                    api_key=secrets.get("hunter_api_key", ""), transport=transport
                ).find_decision_makers(domain, limit=2)
                if hits and "hunter_byok" not in tools_used:
                    tools_used.append("hunter_byok")
                candidates.extend(hits)
            except Exception as exc:  # noqa: BLE001
                logger.warning("stage4_hunter_error", domain=domain, error=str(exc))
        return candidates

    async def _run_stage4_dm_enrichment(
        self,
        *,
        actor: OrgContext,
        leads: list[dict[str, Any]],
        stage3_emails: dict[str, list[str]],
        wf_cfg: dict[str, Any],
        disabled_adapters: set[str],
        secrets: dict[str, str],
        target_roles: list[str],
        transport: httpx.AsyncBaseTransport | None,
    ) -> tuple[str, int, list[str], int]:
        """Stage 4: Decision-maker enrichment (website emails + Apollo + Hunter + Reacher verify)."""
        t0 = time.monotonic()
        providers = list(wf_cfg.get("enrichment_providers") or ["website_published"])
        use_website = "website_published" in providers
        use_apollo = "apollo_byok" not in disabled_adapters and bool(secrets.get("apollo_api_key"))
        use_hunter = "hunter_byok" not in disabled_adapters and bool(secrets.get("hunter_api_key"))
        if not (use_website or use_apollo or use_hunter):
            return "skipped", 0, [], 0

        verifier = (
            ReacherEmailVerifier(base_url=secrets.get("reacher_url", ""), transport=transport)
            if "reacher_email" not in disabled_adapters
            else None
        )
        tools_used: list[str] = []
        added_count = 0

        for lead in leads:
            lead_uuid = UUID(lead["id"])
            domain = str(lead.get("domain") or "").strip().lower()
            candidates = await self._collect_dm_candidates(
                lead=lead,
                website_emails=stage3_emails.get(lead["id"], []),
                use_website=use_website,
                use_apollo=use_apollo,
                use_hunter=use_hunter,
                secrets=secrets,
                target_roles=target_roles,
                transport=transport,
                tools_used=tools_used,
            )
            seen_emails: set[str] = set()
            for cand in candidates:
                em = str(cand.get("official_email") or "").strip().lower()
                if not em or em in seen_emails:
                    continue
                seen_emails.add(em)
                if verifier is not None:
                    v_res = await verifier.verify(em)
                    if "reacher_email" not in tools_used:
                        tools_used.append("reacher_email")
                    if not v_res.get("deliverable", False):
                        continue
                await self._base.add_decision_maker(
                    actor=actor,
                    lead_id=lead_uuid,
                    full_name=str(cand.get("full_name") or em.split("@", 1)[0]),
                    job_title=str(cand.get("job_title") or ""),
                    official_email=em,
                    linkedin_url=str(cand.get("linkedin_url") or ""),
                    employer_raw=str(lead.get("company_name") or ""),
                    employer_domain=domain,
                )
                added_count += 1

        elapsed = max(1, int((time.monotonic() - t0) * 1000))
        return "completed", added_count, tools_used, elapsed

    @staticmethod
    def _build_honest_stage_steps(
        *,
        autonomy_mode: str,
        queries_count: int,
        discovered_count: int,
        stage3_status: str,
        stage3_out: int,
        stage3_tools: list[str],
        stage3_ms: int,
        stage4_status: str,
        stage4_out: int,
        stage4_tools: list[str],
        stage4_ms: int,
        qualified_count: int,
        providers_used: list[str],
        stage1_ms: int,
        stage2_ms: int,
        stage5_ms: int,
        stage6_status: str = "",
        stage6_out: int | None = None,
        stage7_status: str = "",
        stage7_out: int = 0,
        stage7_tools: list[str] | None = None,
        stage7_ms: int = 0,
    ) -> list[dict[str, Any]]:
        """Build forensic per-stage telemetry reflecting ONLY stages that actually executed."""
        is_copilot = autonomy_mode == "copilot"
        eff_s6_status = stage6_status or ("waiting_human" if is_copilot else "skipped")
        eff_s6_out = (0 if is_copilot else qualified_count) if stage6_out is None else stage6_out
        eff_s7_status = stage7_status or ("pending" if is_copilot else "not_configured")
        stage_specs: dict[int, tuple[str, int, int, list[str], int]] = {
            1: ("completed", 1, queries_count, ["icp_query_engine"], stage1_ms),
            2: ("completed", queries_count, discovered_count, providers_used, stage2_ms),
            3: (stage3_status, discovered_count, stage3_out, stage3_tools, stage3_ms),
            4: (stage4_status, discovered_count, stage4_out, stage4_tools, stage4_ms),
            5: ("completed", discovered_count, qualified_count, ["3axis_scoring_engine"], stage5_ms),
            6: (eff_s6_status, qualified_count, eff_s6_out, [], 0),
            7: (eff_s7_status, qualified_count, stage7_out, list(stage7_tools or []), stage7_ms),
            8: ("pending" if is_copilot else "not_configured", 0, 0, [], 0),
        }
        steps: list[dict[str, Any]] = []
        for meta in WORKFLOW_STAGES_META:
            num = int(meta["number"])
            st, items_in, items_out, tools, dur_ms = stage_specs[num]
            steps.append(
                {
                    "stage_number": num,
                    "key": meta["key"],
                    "icon": meta["icon"],
                    "status": st,
                    "items_in": items_in,
                    "items_out": items_out,
                    "tools_used": tools,
                    "duration_ms": dur_ms,
                }
            )
        return steps

    async def _create_deduped_leads_from_live(
        self,
        *,
        actor: OrgContext,
        campaign_id: UUID,
        live_results: list[LiveSearchResult],
        sector: str,
        country: str,
        default_city: str,
        max_companies: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """Persist Stage 2 live search results while deduplicating against existing tenant domains."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            existing_domains = {
                str(d or "").strip().lower()
                for d in (await session.execute(select(SalesLead.domain))).scalars().all()
                if d
            }
        created: list[dict[str, Any]] = []
        skipped_dupes = 0
        for item in live_results:
            if len(created) >= max_companies:
                break
            norm_dom = str(item.domain or "").strip().lower()
            if norm_dom and norm_dom in existing_domains:
                skipped_dupes += 1
                continue
            lead = await self._base.create_lead(
                actor=actor,
                campaign_id=campaign_id,
                company_name=item.company_name or item.title[:120],
                domain=norm_dom,
                sector=sector,
                country=country,
                city=item.city or default_city,
                source_provider=item.source_provider,
                source_url=item.url,
                signal_text=f"{item.title} {item.snippet}",
                notes=item.snippet[:400],
            )
            if norm_dom:
                existing_domains.add(norm_dom)
            created.append(lead)
        return created, skipped_dupes

    async def _run_stage6_and_7_gate(
        self,
        *,
        actor: OrgContext,
        autonomy_mode: str,
        qualified: list[dict[str, Any]],
        wf_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Populate Stage 6 HITL approvals (copilot) or auto-dispatch high-score leads (hybrid)."""
        if autonomy_mode == "copilot":
            if qualified:
                q_ids = [UUID(str(lead["id"])) for lead in qualified]
                async with tenant_transaction(actor.org_id, self._sf) as session:
                    rows = (
                        await session.execute(select(SalesLead).where(SalesLead.id.in_(q_ids)))
                    ).scalars().all()
                    for row in rows:
                        if row.approval_status in {"none", ""}:
                            row.approval_status = "pending"
            return {
                "final_status": "waiting_human",
                "final_stage": 6,
                "stage6_status": "waiting_human",
                "stage6_out": 0,
                "stage7_status": "pending",
                "stage7_out": 0,
                "stage7_tools": [],
                "stage7_ms": 0,
                "sent_count": 0,
                "llm_tokens": 0,
                "llm_cost": 0.0,
            }

        if autonomy_mode == "hybrid":
            hybrid_thresh = int(wf_cfg.get("hybrid_auto_approve_score") or 80)
            channel = str(wf_cfg.get("outreach_channel") or "email").strip().lower()
            dry_run_ov = bool(wf_cfg.get("outreach_dry_run", True))
            auto_leads: list[dict[str, Any]] = []
            review_leads: list[dict[str, Any]] = []
            for lead in qualified:
                has_verified_dm = any(
                    bool(dm.get("domain_anchored")) and bool(dm.get("official_email"))
                    for dm in (lead.get("decision_makers") or [])
                )
                if int(lead.get("total_score") or 0) >= hybrid_thresh and has_verified_dm:
                    auto_leads.append(lead)
                else:
                    review_leads.append(lead)

            if review_leads:
                rev_ids = [UUID(str(lead["id"])) for lead in review_leads]
                async with tenant_transaction(actor.org_id, self._sf) as session:
                    rows = (
                        await session.execute(select(SalesLead).where(SalesLead.id.in_(rev_ids)))
                    ).scalars().all()
                    for row in rows:
                        if row.approval_status in {"none", ""}:
                            row.approval_status = "pending"

            if auto_leads:
                t_s7 = time.monotonic()
                sent_count = 0
                llm_tokens = 0
                llm_cost = 0.0
                auto_ids = [UUID(str(lead["id"])) for lead in auto_leads]
                async with tenant_transaction(actor.org_id, self._sf) as session:
                    rows = (
                        await session.execute(select(SalesLead).where(SalesLead.id.in_(auto_ids)))
                    ).scalars().all()
                    for row in rows:
                        row.approval_status = "approved"
                        row.approval_note = f"Hybrid auto-approved (score >= {hybrid_thresh})"
                for lead in auto_leads:
                    try:
                        msg = await self._base.send_outreach(
                            actor=actor,
                            lead_id=UUID(str(lead["id"])),
                            channel=channel,
                            step_number=1,
                            dry_run_override=dry_run_ov,
                        )
                        sent_count += 1
                        llm_tokens += int(msg.get("llm_tokens_used") or 0)
                        llm_cost += float(msg.get("estimated_cost_usd") or 0.0)
                    except AppError as exc:
                        logger.warning("hybrid_stage7_blocked", lead_id=str(lead["id"]), code=exc.code)
                s7_ms = max(1, int((time.monotonic() - t_s7) * 1000))
                return {
                    "final_status": "waiting_human" if review_leads else "partial",
                    "final_stage": 7,
                    "stage6_status": "completed",
                    "stage6_out": len(auto_leads),
                    "stage7_status": "completed" if sent_count > 0 else "skipped",
                    "stage7_out": sent_count,
                    "stage7_tools": [channel] if sent_count > 0 else [],
                    "stage7_ms": s7_ms,
                    "sent_count": sent_count,
                    "llm_tokens": llm_tokens,
                    "llm_cost": llm_cost,
                }

        return {
            "final_status": "partial",
            "final_stage": 5,
            "stage6_status": "skipped",
            "stage6_out": len(qualified),
            "stage7_status": "not_configured",
            "stage7_out": 0,
            "stage7_tools": [],
            "stage7_ms": 0,
            "sent_count": 0,
            "llm_tokens": 0,
            "llm_cost": 0.0,
        }

    async def execute_workflow_run(
        self,
        *,
        actor: OrgContext,
        campaign_id: UUID,
        auth_service: AuthService | None = None,
        use_live_search: bool = True,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        """Execute wired AI Sales workflow stages (1–7) with domain dedup and honest per-stage telemetry."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            camp = (
                await session.execute(select(SalesCampaign).where(SalesCampaign.id == campaign_id))
            ).scalar_one_or_none()
            if camp is None:
                raise AppError("ai_sales.campaign_not_found", status_code=404)
            camp_name = camp.name
            sector = camp.sector
            country = camp.country
            cities = list(camp.cities_json or ([camp.city] if camp.city else ["Cairo"]))
            keywords = list(camp.keywords_json or ["محاسب مقاولات", "برنامج ERP"])
            sources = list(camp.discovery_sources_json or ["osm_overpass", "mena_portals"])
            target_roles = list(camp.target_roles_json or ["CEO", "CFO", "Operations Manager"])
            autonomy_mode = camp.autonomy_mode or "copilot"
            wf_cfg = {**DEFAULT_WORKFLOW_CONFIG, **dict(camp.workflow_config_json or {})}

        t_s1 = time.monotonic()
        queries = generate_icp_queries(sector=sector, country=country, city=cities[0])
        stage1_ms = max(1, int((time.monotonic() - t_s1) * 1000))

        settings_svc = AISalesSettingsService(self._sf)
        tenant_cfg = await settings_svc.get_settings(actor.org_id, auth_service)
        disabled_set = {a["id"] for a in tenant_cfg["adapters"] if not a["enabled"]}
        secrets = await settings_svc.load_provider_secrets(actor.org_id, auth_service)
        keys = await self._resolve_search_keys(actor.org_id, auth_service)
        primary_query = f"{keywords[0]} {cities[0]} {country}" if keywords else queries[0]["query"]

        t_s2 = time.monotonic()
        live_results: list[LiveSearchResult] = []
        providers_used: list[str] = []
        if use_live_search:
            live_results, providers_used = await self._run_live_search_waterfall(
                sources=sources,
                query=primary_query,
                sector=sector,
                country=country,
                cities=cities,
                keys=keys,
                disabled_adapters=disabled_set,
                apify_actor_id=str(wf_cfg.get("apify_actor_id") or "compass~google-maps-extractor"),
                transport=http_transport,
            )

        created_leads: list[dict[str, Any]] = []
        skipped_duplicates = 0
        max_companies = max(1, min(int(wf_cfg.get("max_companies") or 8), 20))
        if live_results:
            created_leads, skipped_duplicates = await self._create_deduped_leads_from_live(
                actor=actor,
                campaign_id=campaign_id,
                live_results=live_results,
                sector=sector,
                country=country,
                default_city=cities[0],
                max_companies=max_companies,
            )
        else:
            providers_used.append("icp_discovery_pack")
            created_leads = await self._base.run_campaign_discovery(actor=actor, campaign_id=campaign_id)
        stage2_ms = max(1, int((time.monotonic() - t_s2) * 1000))

        s3_status, s3_out, s3_tools, s3_emails, stage3_ms = await self._run_stage3_web_profiling(
            actor=actor,
            leads=created_leads,
            wf_cfg=wf_cfg,
            tenant_cfg=tenant_cfg,
            disabled_adapters=disabled_set,
            secrets=secrets,
            transport=http_transport,
        )

        s4_status, s4_out, s4_tools, stage4_ms = await self._run_stage4_dm_enrichment(
            actor=actor,
            leads=created_leads,
            stage3_emails=s3_emails,
            wf_cfg=wf_cfg,
            disabled_adapters=disabled_set,
            secrets=secrets,
            target_roles=target_roles,
            transport=http_transport,
        )

        t_s5 = time.monotonic()
        min_score = int(wf_cfg.get("min_score_threshold") or 40)
        refreshed_leads: list[dict[str, Any]] = []
        for lead in created_leads:
            rescored = await self._base.rescore_lead(actor=actor, lead_id=UUID(lead["id"]))
            refreshed_leads.append(rescored)
        qualified = [lead for lead in refreshed_leads if int(lead.get("total_score", 0)) >= min_score]
        stage5_ms = max(1, int((time.monotonic() - t_s5) * 1000))

        gate_res = await self._run_stage6_and_7_gate(
            actor=actor,
            autonomy_mode=autonomy_mode,
            qualified=qualified,
            wf_cfg=wf_cfg,
        )
        final_status = str(gate_res["final_status"])
        final_stage = int(gate_res["final_stage"])
        sent_count = int(gate_res["sent_count"])
        llm_tokens = int(gate_res["llm_tokens"])
        llm_cost = float(gate_res["llm_cost"])
        steps_summary = self._build_honest_stage_steps(
            autonomy_mode=autonomy_mode,
            queries_count=len(queries),
            discovered_count=len(created_leads),
            stage3_status=s3_status,
            stage3_out=s3_out,
            stage3_tools=s3_tools,
            stage3_ms=stage3_ms,
            stage4_status=s4_status,
            stage4_out=s4_out,
            stage4_tools=s4_tools,
            stage4_ms=stage4_ms,
            qualified_count=len(qualified),
            providers_used=providers_used,
            stage1_ms=stage1_ms,
            stage2_ms=stage2_ms,
            stage5_ms=stage5_ms,
            stage6_status=str(gate_res["stage6_status"]),
            stage6_out=int(gate_res["stage6_out"]),
            stage7_status=str(gate_res["stage7_status"]),
            stage7_out=int(gate_res["stage7_out"]),
            stage7_tools=list(gate_res["stage7_tools"]),
            stage7_ms=int(gate_res["stage7_ms"]),
        )

        events = [
            {"stage": 1, "message": f"Generated {len(queries)} ICP queries for {sector} ({country}) in {stage1_ms}ms"},
            {
                "stage": 2,
                "message": (
                    f"Discovered {len(created_leads)} new companies ({skipped_duplicates} duplicate domains skipped) "
                    f"via {', '.join(providers_used)} in {stage2_ms}ms"
                ),
            },
            {"stage": 3, "message": f"Web profiling ({s3_status}): profiled {s3_out}/{len(created_leads)} sites via {', '.join(s3_tools) or 'none'} in {stage3_ms}ms"},
            {"stage": 4, "message": f"Decision-maker enrichment ({s4_status}): added {s4_out} verified contacts via {', '.join(s4_tools) or 'none'} in {stage4_ms}ms"},
            {"stage": 5, "message": f"3-Axis AI Scoring qualified {len(qualified)}/{len(refreshed_leads)} leads (threshold {min_score}) in {stage5_ms}ms"},
            {
                "stage": final_stage,
                "message": (
                    f"Autonomy mode '{autonomy_mode}' -> status '{final_status}'"
                    + (f" ({sent_count} outreach dispatched)" if sent_count else "")
                ),
            },
        ]

        async with tenant_transaction(actor.org_id, self._sf) as session:
            run = SalesWorkflowRun(
                org_id=actor.org_id,
                campaign_id=campaign_id,
                campaign_name=camp_name,
                trigger_type="manual",
                autonomy_mode=autonomy_mode,
                status=final_status,
                current_stage=final_stage,
                discovered_count=len(created_leads),
                qualified_count=len(qualified),
                sent_count=sent_count,
                handed_off_count=0,
                skipped_duplicates=skipped_duplicates,
                llm_tokens_used=llm_tokens,
                estimated_cost_usd=Decimal(f"{max(0.0, llm_cost):.6f}"),
                providers_used_json=providers_used,
                steps_json=steps_summary,
                events_json=events,
            )
            session.add(run)
            await session.flush()
            run_id = str(run.id)

        return {
            "id": run_id,
            "campaign_id": str(campaign_id),
            "campaign_name": camp_name,
            "status": final_status,
            "autonomy_mode": autonomy_mode,
            "current_stage": final_stage,
            "discovered_count": len(created_leads),
            "qualified_count": len(qualified),
            "sent_count": sent_count,
            "handed_off_count": 0,
            "skipped_duplicates": skipped_duplicates,
            "llm_tokens_used": llm_tokens,
            "estimated_cost_usd": round(llm_cost, 6),
            "providers_used": providers_used,
            "steps": steps_summary,
            "events": events,
        }

    async def list_workflow_runs(self, org_id: UUID, limit: int = 12) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(SalesWorkflowRun).order_by(SalesWorkflowRun.created_at.desc()).limit(limit))
            ).scalars().all()
        return [
            {
                "id": str(r.id),
                "campaign_id": str(r.campaign_id) if r.campaign_id else "",
                "campaign_name": r.campaign_name,
                "status": r.status,
                "autonomy_mode": r.autonomy_mode,
                "current_stage": r.current_stage,
                "discovered_count": r.discovered_count,
                "qualified_count": r.qualified_count,
                "sent_count": int(r.sent_count or 0),
                "handed_off_count": int(r.handed_off_count or 0),
                "skipped_duplicates": int(r.skipped_duplicates or 0),
                "llm_tokens_used": int(r.llm_tokens_used or 0),
                "estimated_cost_usd": float(r.estimated_cost_usd or 0),
                "providers_used": list(r.providers_used_json or []),
                "steps": list(r.steps_json or []),
                "events": list(r.events_json or []),
                "created_at": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
            }
            for r in rows
        ]
