"""Studio, Live Multi-Provider Discovery Waterfall, Lookalike, Sequences, Inbox & Odoo 19 Push."""

from __future__ import annotations

import os
import time
from collections import Counter
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction
from framework.runtime.sequences import SequenceService
from framework.security.service import AuthService
from modules.ai_sales.adapters import (
    ApifyActorProvider,
    GooglePlacesProvider,
    IndexedSocialIntentProvider,
    MetaAdLibraryProvider,
)
from modules.ai_sales.engine import (
    detect_buying_signals,
    generate_icp_queries,
    score_lead,
)
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesCampaign,
    SalesLead,
    SalesSequence,
    SalesWorkflowRun,
)
from modules.ai_sales.providers import (
    CAMPAIGN_TEMPLATES,
    DEFAULT_SEQUENCE_STEPS,
    WORKFLOW_STAGES_META,
    BraveSearchProvider,
    LiveSearchResult,
    MenaPortalsRssProvider,
    OpenStreetMapOverpassProvider,
    SerperSearchProvider,
    audit_domain_health,
    import_icp_from_website,
)
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import DEFAULT_WORKFLOW_CONFIG, AISalesSettingsService
from modules.odoo_connector.client import OdooConnectionConfig, OdooConnectorClient


def _split_csv_list(raw: str) -> list[str]:
    return [part.strip() for part in (raw or "").replace("،", ",").split(",") if part.strip()]


class AISalesStudioService:
    """High-level orchestration for the 8-Stage AI Sales Studio, Live Providers, Sequences, Inbox & Odoo 19 Push."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        event_bus: EventBus | None = None,
        chatter: ChatterService | None = None,
        sequences: SequenceService | None = None,
        agent_runtime: DurableAgentRuntime | None = None,
    ) -> None:
        self._sf = session_factory
        self._bus = event_bus
        self._chatter = chatter
        self._sequences = sequences
        self._agent_runtime = agent_runtime
        self._base = AISalesService(
            session_factory,
            event_bus=event_bus,
            chatter=chatter,
            sequences=sequences,
            agent_runtime=agent_runtime,
        )

    async def _resolve_search_keys(
        self,
        org_id: UUID,
        auth_service: AuthService | None,
    ) -> dict[str, str]:
        return await AISalesSettingsService(self._sf).load_provider_secrets(org_id, auth_service)

    async def _resolve_odoo_config(
        self,
        org_id: UUID,
        auth_service: AuthService | None,
    ) -> OdooConnectionConfig | None:
        base_url = os.environ.get("ODOO_URL", "").strip()
        database = os.environ.get("ODOO_DB", "").strip()
        api_key = os.environ.get("ODOO_API_KEY", "").strip()
        username = os.environ.get("ODOO_USERNAME", "").strip()
        if auth_service is not None:
            try:
                sec = await auth_service.get_secret(org_id=org_id, namespace="odoo", secret_key="connection")
                base_url = str(sec.get("base_url") or "").strip() or base_url
                database = str(sec.get("database") or "").strip() or database
                api_key = str(sec.get("api_key") or "").strip() or api_key
                username = str(sec.get("username") or "").strip() or username
            except AppError:
                pass
        if base_url and database and api_key:
            return OdooConnectionConfig(base_url=base_url, database=database, api_key=api_key, username=username)
        return None

    async def get_studio_summary(
        self,
        org_id: UUID,
        *,
        auth_service: AuthService | None = None,
    ) -> dict[str, Any]:
        keys = await self._resolve_search_keys(org_id, auth_service)
        odoo_cfg = await self._resolve_odoo_config(org_id, auth_service)
        async with tenant_transaction(org_id, self._sf) as session:
            total_leads = int((await session.execute(select(func.count(SalesLead.id)))).scalar_one() or 0)
            hot_leads = int(
                (await session.execute(select(func.count(SalesLead.id)).where(SalesLead.temperature == "hot"))).scalar_one()
                or 0
            )
            odoo_synced = int(
                (await session.execute(select(func.count(SalesLead.id)).where(SalesLead.odoo_lead_id != ""))).scalar_one()
                or 0
            )
            campaigns_count = int((await session.execute(select(func.count(SalesCampaign.id)))).scalar_one() or 0)
            runs_count = int((await session.execute(select(func.count(SalesWorkflowRun.id)))).scalar_one() or 0)
            sequences_count = int((await session.execute(select(func.count(SalesSequence.id)))).scalar_one() or 0)
            inbound_count = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(OutreachMessage.direction == "inbound")
                    )
                ).scalar_one()
                or 0
            )
            hitl_count = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(OutreachMessage.hitl_thread_id != "")
                    )
                ).scalar_one()
                or 0
            )
        return {
            "total_leads": total_leads,
            "stage1_target": 50,
            "hot_leads": hot_leads,
            "odoo_synced": odoo_synced,
            "campaigns_count": campaigns_count,
            "runs_count": runs_count,
            "sequences_count": sequences_count,
            "inbound_count": inbound_count,
            "hitl_count": hitl_count,
            "providers": [
                {"id": "osm_overpass", "ready": True, "tier": "free"},
                {"id": "mena_portals", "ready": True, "tier": "free"},
                {"id": "brave", "ready": bool(keys["brave_api_key"]), "tier": "key"},
                {"id": "serper", "ready": bool(keys["serper_api_key"]), "tier": "key"},
                {"id": "odoo19", "ready": odoo_cfg is not None, "tier": "crm"},
            ],
        }

    async def list_campaigns_enriched(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            campaigns = (
                await session.execute(select(SalesCampaign).order_by(SalesCampaign.created_at.desc()))
            ).scalars().all()
            leads = (await session.execute(select(SalesLead))).scalars().all()
            runs = (await session.execute(select(SalesWorkflowRun))).scalars().all()
            msgs = (await session.execute(select(OutreachMessage.lead_id))).all()

        lead_to_camp = {str(lead.id): str(lead.campaign_id) for lead in leads if lead.campaign_id}
        lead_counts = Counter(str(lead.campaign_id) for lead in leads if lead.campaign_id)
        odoo_counts = Counter(str(lead.campaign_id) for lead in leads if lead.campaign_id and lead.odoo_lead_id)
        approval_counts = Counter(
            str(lead.campaign_id) for lead in leads if lead.campaign_id and lead.approval_status == "pending"
        )
        inbox_counts = Counter(lead_to_camp[str(m[0])] for m in msgs if str(m[0]) in lead_to_camp)
        run_counts = Counter(str(r.campaign_id) for r in runs if r.campaign_id)
        last_run_status: dict[str, str] = {}
        for r in runs:
            if r.campaign_id and str(r.campaign_id) not in last_run_status:
                last_run_status[str(r.campaign_id)] = r.status

        out: list[dict[str, Any]] = []
        for c in campaigns:
            cid = str(c.id)
            out.append(
                {
                    "id": cid,
                    "code": c.code or "",
                    "name": c.name,
                    "sector": c.sector,
                    "country": c.country,
                    "city": c.city,
                    "autonomy_mode": c.autonomy_mode or "copilot",
                    "schedule_interval": c.schedule_interval or "manual",
                    "signal_logic": c.signal_logic or "OR",
                    "source_website_url": c.source_website_url or "",
                    "discovery_sources": list(c.discovery_sources_json or ["osm_overpass", "mena_portals"]),
                    "keywords": list(c.keywords_json or []),
                    "cities": list(c.cities_json or ([c.city] if c.city else [])),
                    "target_roles": list(c.target_roles_json or []),
                    "intent_phrases": list(c.intent_phrases_json or []),
                    "required_signals": list(c.required_signals_json or []),
                    "excluded_signals": list(c.excluded_signals_json or []),
                    "workflow_config": {**DEFAULT_WORKFLOW_CONFIG, **dict(c.workflow_config_json or {})},
                    "is_lookalike": bool(c.is_lookalike),
                    "is_active": bool(c.is_active),
                    "status": last_run_status.get(cid, "ready"),
                    "leads_count": lead_counts.get(cid, 0),
                    "runs_count": run_counts.get(cid, 0),
                    "approvals_count": approval_counts.get(cid, 0),
                    "inbox_count": inbox_counts.get(cid, 0),
                    "odoo_count": odoo_counts.get(cid, 0),
                }
            )
        return out

    async def create_studio_campaign(
        self,
        *,
        actor: OrgContext,
        name: str,
        sector: str = "construction",
        country: str = "EG",
        cities: list[str] | None = None,
        keywords: list[str] | None = None,
        excluded_signals: list[str] | None = None,
        target_roles: list[str] | None = None,
        intent_phrases: list[str] | None = None,
        required_signals: list[str] | None = None,
        signal_logic: str = "OR",
        discovery_sources: list[str] | None = None,
        autonomy_mode: str = "copilot",
        schedule_interval: str = "manual",
        source_website_url: str = "",
        workflow_config: dict[str, Any] | None = None,
        is_lookalike: bool = False,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if len(clean_name) < 2:
            raise AppError("ai_sales.campaign_name_required", status_code=422)
        clean_cities = cities or ["Cairo"]
        clean_country = (country or "EG").strip().upper()[:8]
        queries = generate_icp_queries(sector=sector, country=clean_country, city=clean_cities[0])
        sources = discovery_sources or ["osm_overpass", "mena_portals"]
        merged_wf = {**DEFAULT_WORKFLOW_CONFIG, **(workflow_config or {})}

        code = ""
        if self._sequences is not None:
            code = await self._sequences.next_code(actor.org_id, "ai_sales.campaign", default_prefix="CMP/")

        async with tenant_transaction(actor.org_id, self._sf) as session:
            camp = SalesCampaign(
                org_id=actor.org_id,
                code=code,
                name=clean_name,
                sector=sector,
                country=clean_country,
                city=clean_cities[0][:80],
                target_roles_json=target_roles or ["CEO", "CFO", "Operations Manager", "Cost Controller"],
                required_signals_json=required_signals or ["NO_ERP_DETECTED", "HIRING_ROLE", "EXPANSION_PROJECT"],
                excluded_signals_json=excluded_signals or ["شركة برمجيات", "شريك أودو"],
                generated_queries_json=queries,
                autonomy_mode=autonomy_mode if autonomy_mode in {"copilot", "hybrid", "sandbox"} else "copilot",
                schedule_interval=schedule_interval if schedule_interval in {"manual", "daily", "weekly"} else "manual",
                signal_logic=signal_logic if signal_logic in {"OR", "AND"} else "OR",
                source_website_url=source_website_url.strip()[:512],
                discovery_sources_json=sources,
                keywords_json=keywords or ["محاسب مقاولات", "مستخلصات", "برنامج ERP"],
                cities_json=clean_cities,
                intent_phrases_json=intent_phrases or [],
                workflow_config_json=merged_wf,
                is_lookalike=is_lookalike,
            )
            session.add(camp)
            await session.flush()
            cid = camp.id

        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.campaign.created",
                    org_id=actor.org_id,
                    payload={"campaign_id": str(cid), "sector": sector, "autonomy_mode": autonomy_mode, "actor_id": str(actor.user_id)},
                )
            )
        return {"id": str(cid), "name": clean_name, "sector": sector, "autonomy_mode": autonomy_mode, "workflow_config": merged_wf}

    async def update_studio_campaign(
        self,
        *,
        actor: OrgContext,
        campaign_id: UUID,
        name: str,
        sector: str,
        country: str,
        cities: list[str],
        keywords: list[str],
        excluded_signals: list[str],
        target_roles: list[str],
        intent_phrases: list[str],
        required_signals: list[str],
        signal_logic: str,
        discovery_sources: list[str],
        autonomy_mode: str,
        schedule_interval: str,
        source_website_url: str,
        workflow_config: dict[str, Any],
    ) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            camp = (
                await session.execute(select(SalesCampaign).where(SalesCampaign.id == campaign_id))
            ).scalar_one_or_none()
            if camp is None:
                raise AppError("ai_sales.campaign_not_found", status_code=404)
            clean_cities = cities or ["Cairo"]
            camp.name = name.strip() or camp.name
            camp.sector = sector
            camp.country = (country or "EG").strip().upper()[:8]
            camp.city = clean_cities[0][:80]
            camp.cities_json = clean_cities
            camp.keywords_json = keywords
            camp.excluded_signals_json = excluded_signals
            camp.target_roles_json = target_roles
            camp.intent_phrases_json = intent_phrases
            camp.required_signals_json = required_signals
            camp.signal_logic = signal_logic if signal_logic in {"OR", "AND"} else "OR"
            camp.discovery_sources_json = discovery_sources or ["osm_overpass", "mena_portals"]
            camp.autonomy_mode = autonomy_mode if autonomy_mode in {"copilot", "hybrid", "sandbox"} else "copilot"
            camp.schedule_interval = schedule_interval if schedule_interval in {"manual", "daily", "weekly"} else "manual"
            camp.source_website_url = source_website_url.strip()[:512]
            camp.workflow_config_json = {**DEFAULT_WORKFLOW_CONFIG, **dict(camp.workflow_config_json or {}), **workflow_config}
            return {"id": str(camp.id), "name": camp.name, "workflow_config": camp.workflow_config_json}

    async def create_campaign_from_template(self, *, actor: OrgContext, template_id: str) -> dict[str, Any]:
        tpl = next((t for t in CAMPAIGN_TEMPLATES if t["template_id"] == template_id), None)
        if tpl is None:
            raise AppError("ai_sales.template_not_found", status_code=404)
        names = {
            "construction_eg_odoo": "شركات المقاولات — مصر (Odoo 19 المستخلصات)",
            "real_estate_eg_sa": "التطوير العقاري — مصر والسعودية (الشيكات والأقساط)",
            "car_rental_sandbox": "تأجير السيارات والأساطيل — معاينة سريعة 1→8",
        }
        return await self.create_studio_campaign(
            actor=actor,
            name=names.get(template_id, template_id),
            sector=str(tpl["sector"]),
            country=str(tpl["country"]),
            cities=list(tpl["cities"]),
            keywords=list(tpl["keywords"]),
            excluded_signals=list(tpl["excluded_signals"]),
            target_roles=list(tpl["target_roles"]),
            intent_phrases=list(tpl["intent_phrases"]),
            required_signals=list(tpl["required_signals"]),
            signal_logic=str(tpl["signal_logic"]),
            discovery_sources=list(tpl["discovery_sources"]),
            autonomy_mode=str(tpl["autonomy_mode"]),
            schedule_interval=str(tpl["schedule_interval"]),
        )

    async def create_lookalike_campaign(self, *, actor: OrgContext) -> dict[str, Any]:
        """Analyzes top won/handed_off/interested/high-score leads to generate an optimized Lookalike campaign."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            top_leads = (
                await session.execute(
                    select(SalesLead)
                    .where((SalesLead.stage.in_(["interested", "handed_off"])) | (SalesLead.total_score >= 60))
                    .order_by(SalesLead.total_score.desc())
                    .limit(10)
                )
            ).scalars().all()

        if not top_leads:
            raise AppError("ai_sales.lookalike_no_seeds", status_code=400)

        top_sector = Counter(lead.sector or "construction" for lead in top_leads).most_common(1)[0][0]
        top_country = Counter(lead.country or "EG" for lead in top_leads).most_common(1)[0][0]
        top_cities = [c for c, _ in Counter(lead.city for lead in top_leads if lead.city).most_common(4)] or ["Cairo"]
        sig_counts: Counter[str] = Counter()
        for lead in top_leads:
            for sig in lead.signals_json or []:
                if isinstance(sig, dict) and sig.get("code"):
                    sig_counts[str(sig["code"])] += 1
        top_signals = [s for s, _ in sig_counts.most_common(4)] or ["NO_ERP_DETECTED", "HIRING_ROLE", "EXPANSION_PROJECT"]

        created = await self.create_studio_campaign(
            actor=actor,
            name=f"Lookalike — {top_sector} ({top_country})",
            sector=top_sector,
            country=top_country,
            cities=top_cities,
            required_signals=top_signals,
            discovery_sources=["osm_overpass", "mena_portals", "brave", "serper"],
            autonomy_mode="copilot",
            is_lookalike=True,
        )
        created["seed_count"] = len(top_leads)
        created["seed_companies"] = [lead.company_name for lead in top_leads[:5]]
        return created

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
        """Executes enabled open sources first ($0), then keyed APIs while respecting tenant disabled adapters."""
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

    @staticmethod
    def _build_honest_stage_steps(
        *,
        autonomy_mode: str,
        queries_count: int,
        discovered_count: int,
        qualified_count: int,
        providers_used: list[str],
        stage1_ms: int,
        stage2_ms: int,
        stage5_ms: int,
    ) -> list[dict[str, Any]]:
        """Build forensic per-stage telemetry reflecting ONLY stages that actually executed."""
        is_copilot = autonomy_mode == "copilot"
        stage_specs: dict[int, tuple[str, int, int, list[str], int]] = {
            1: ("completed", 1, queries_count, ["icp_query_engine"], stage1_ms),
            2: ("completed", queries_count, discovered_count, providers_used, stage2_ms),
            3: ("not_configured", discovered_count, 0, [], 0),
            4: ("not_configured", discovered_count, 0, [], 0),
            5: ("completed", discovered_count, qualified_count, ["3axis_scoring_engine"], stage5_ms),
            6: (
                "waiting_human" if is_copilot else "skipped",
                qualified_count,
                0 if is_copilot else qualified_count,
                [],
                0,
            ),
            7: ("pending" if is_copilot else "not_configured", qualified_count, 0, [], 0),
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

    async def execute_workflow_run(
        self,
        *,
        actor: OrgContext,
        campaign_id: UUID,
        auth_service: AuthService | None = None,
        use_live_search: bool = True,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        """Executes the wired AI Sales workflow stages and persists honest per-stage telemetry."""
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
            autonomy_mode = camp.autonomy_mode or "copilot"
            wf_cfg = {**DEFAULT_WORKFLOW_CONFIG, **dict(camp.workflow_config_json or {})}

        t_s1 = time.monotonic()
        queries = generate_icp_queries(sector=sector, country=country, city=cities[0])
        stage1_ms = max(1, int((time.monotonic() - t_s1) * 1000))

        tenant_cfg = await AISalesSettingsService(self._sf).get_settings(actor.org_id, auth_service)
        disabled_set = {a["id"] for a in tenant_cfg["adapters"] if not a["enabled"]}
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
        if live_results:
            for item in live_results[:4]:
                lead = await self._base.create_lead(
                    actor=actor,
                    campaign_id=campaign_id,
                    company_name=item.company_name or item.title[:120],
                    domain=item.domain,
                    sector=sector,
                    country=country,
                    city=item.city or cities[0],
                    source_provider=item.source_provider,
                    source_url=item.url,
                    signal_text=f"{item.title} {item.snippet}",
                    notes=item.snippet[:400],
                )
                created_leads.append(lead)
        else:
            providers_used.append("icp_discovery_pack")
            created_leads = await self._base.run_campaign_discovery(actor=actor, campaign_id=campaign_id)
        stage2_ms = max(1, int((time.monotonic() - t_s2) * 1000))

        t_s5 = time.monotonic()
        qualified = [lead for lead in created_leads if int(lead.get("total_score", 0)) >= 40]
        stage5_ms = max(1, int((time.monotonic() - t_s5) * 1000))

        final_status = "waiting_human" if autonomy_mode == "copilot" else "partial"
        final_stage = 6 if autonomy_mode == "copilot" else 5
        steps_summary = self._build_honest_stage_steps(
            autonomy_mode=autonomy_mode,
            queries_count=len(queries),
            discovered_count=len(created_leads),
            qualified_count=len(qualified),
            providers_used=providers_used,
            stage1_ms=stage1_ms,
            stage2_ms=stage2_ms,
            stage5_ms=stage5_ms,
        )

        events = [
            {"stage": 1, "message": f"Generated {len(queries)} ICP queries for {sector} ({country}) in {stage1_ms}ms"},
            {"stage": 2, "message": f"Discovered {len(created_leads)} companies via {', '.join(providers_used)} in {stage2_ms}ms"},
            {"stage": 3, "message": "Web profiling not wired in runner yet (status: not_configured)"},
            {"stage": 4, "message": "Decision-maker enrichment not wired in runner yet (status: not_configured)"},
            {"stage": 5, "message": f"3-Axis AI Scoring qualified {len(qualified)}/{len(created_leads)} leads in {stage5_ms}ms"},
            {"stage": final_stage, "message": f"Autonomy mode '{autonomy_mode}' -> status '{final_status}'"},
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
                "providers_used": list(r.providers_used_json or []),
                "steps": list(r.steps_json or []),
                "events": list(r.events_json or []),
                "created_at": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
            }
            for r in rows
        ]

    async def list_sequences(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (await session.execute(select(SalesSequence).order_by(SalesSequence.created_at.desc()))).scalars().all()
        return [
            {
                "id": str(s.id),
                "campaign_id": str(s.campaign_id) if s.campaign_id else "",
                "name": s.name,
                "channel": s.channel,
                "steps": list(s.steps_json or list(DEFAULT_SEQUENCE_STEPS)),
                "stop_on_reply": bool(s.stop_on_reply),
                "stop_on_pdpl": bool(s.stop_on_pdpl),
                "enrolled_count": int(s.enrolled_count or 0),
                "active_count": int(s.active_count or 0),
                "replied_count": int(s.replied_count or 0),
                "is_active": bool(s.is_active),
            }
            for s in rows
        ]

    async def create_sequence(
        self,
        *,
        actor: OrgContext,
        name: str,
        channel: str = "email",
        campaign_id: UUID | None = None,
        steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        if len(clean_name) < 2:
            raise AppError("ai_sales.sequence_name_required", status_code=422)
        seq_steps = steps or list(DEFAULT_SEQUENCE_STEPS)
        async with tenant_transaction(actor.org_id, self._sf) as session:
            seq = SalesSequence(
                org_id=actor.org_id,
                campaign_id=campaign_id,
                name=clean_name,
                channel=channel if channel in {"email", "linkedin", "whatsapp"} else "email",
                steps_json=seq_steps,
                stop_on_reply=True,
                stop_on_pdpl=True,
                is_active=True,
            )
            session.add(seq)
            await session.flush()
            sid = str(seq.id)
        return {"id": sid, "name": clean_name, "channel": channel, "steps": seq_steps}

    async def enroll_qualified_in_sequence(self, *, actor: OrgContext, sequence_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            seq = (
                await session.execute(select(SalesSequence).where(SalesSequence.id == sequence_id))
            ).scalar_one_or_none()
            if seq is None:
                raise AppError("ai_sales.sequence_not_found", status_code=404)
            eligible = (
                await session.execute(
                    select(SalesLead).where(
                        SalesLead.suppressed.is_(False),
                        SalesLead.total_score >= 40,
                        SalesLead.stage.in_(["scored", "outreach_sent", "replied", "interested"]),
                    )
                )
            ).scalars().all()
            seq.enrolled_count = len(eligible)
            seq.active_count = len([lead for lead in eligible if lead.stage in {"scored", "outreach_sent"}])
            seq.replied_count = len([lead for lead in eligible if lead.stage in {"replied", "interested"}])
            return {
                "sequence_id": str(seq.id),
                "enrolled_count": seq.enrolled_count,
                "active_count": seq.active_count,
                "replied_count": seq.replied_count,
            }

    async def list_inbox_messages(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(
                    select(OutreachMessage, SalesLead)
                    .join(SalesLead, OutreachMessage.lead_id == SalesLead.id)
                    .order_by(OutreachMessage.created_at.desc())
                    .limit(60)
                )
            ).all()
        return [
            {
                "id": str(msg.id),
                "lead_id": str(lead.id),
                "lead_code": lead.code or "",
                "company_name": lead.company_name,
                "domain": lead.domain,
                "stage": lead.stage,
                "temperature": lead.temperature,
                "total_score": lead.total_score,
                "suppressed": bool(lead.suppressed),
                "direction": msg.direction,
                "channel": msg.channel,
                "subject": msg.subject or "",
                "body": msg.body or "",
                "status": msg.status,
                "hitl_thread_id": msg.hitl_thread_id or "",
                "created_at": msg.created_at.strftime("%Y-%m-%d %H:%M") if msg.created_at else "",
            }
            for msg, lead in rows
        ]

    async def push_lead_to_odoo(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        auth_service: AuthService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        xmlrpc_executor: Any | None = None,
    ) -> dict[str, Any]:
        """Push a qualified SalesLead directly into Odoo 19 `crm.lead` via OdooConnectorClient."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            dms = (
                await session.execute(select(LeadDecisionMaker).where(LeadDecisionMaker.lead_id == lead.id))
            ).scalars().all()
            verified_dm = next((d for d in dms if d.domain_anchored and d.official_email), None)
            primary_email = verified_dm.official_email if verified_dm else ""
            primary_contact = verified_dm.full_name if verified_dm else ""
            signals_text = ", ".join(str(s.get("code") or "") for s in (lead.signals_json or []))
            description = (
                f"AI Sales Score: {lead.total_score}% ({lead.temperature.upper()})\n"
                f"Fit: {lead.company_fit_pct}% | Intent: {lead.buying_intent_pct}% | Contact: {lead.contact_confidence_pct}%\n"
                f"Domain: {lead.domain} | Sector: {lead.sector} | Market: {lead.country}/{lead.city}\n"
                f"Current ERP: {lead.current_erp}\n"
                f"Signals: {signals_text or 'None'}\n"
                f"Handoff Brief: {lead.handoff_summary or lead.notes}"
            )
            payload = {
                "name": f"[AI Sales] {lead.company_name} ({lead.total_score}%)",
                "partner_name": lead.company_name,
                "contact_name": primary_contact,
                "email_from": primary_email,
                "description": description,
            }
            lead_code = lead.code or str(lead.id)[:8]

        odoo_cfg = await self._resolve_odoo_config(actor.org_id, auth_service)
        if odoo_cfg is not None:
            client = OdooConnectorClient(odoo_cfg, transport=transport, xmlrpc_executor=xmlrpc_executor)
            data, protocol = await client.call_model("crm.lead", "create", payload={"vals_list": [payload]})
            external_id = str(data[0]) if isinstance(data, list) and data else str(data)
            mode = f"live_{protocol}"
        else:
            external_id = f"ODOO-PREVIEW-{lead_code}"
            mode = "preview_no_vault_credentials"

        async with tenant_transaction(actor.org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            lead.odoo_lead_id = external_id
            if lead.stage in {"discovered", "enriched", "scored", "replied", "interested"}:
                lead.stage = "handed_off"

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                author_id=actor.user_id,
                author_name="Odoo 19 Sync",
                body=f"Odoo 19 crm.lead sync ({mode}) -> #{external_id}",
                message_type="ai_note",
            )

        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.lead.pushed_to_odoo",
                    org_id=actor.org_id,
                    payload={"lead_id": str(lead_id), "odoo_lead_id": external_id, "mode": mode, "actor_id": str(actor.user_id)},
                )
            )
        return {"lead_id": str(lead_id), "odoo_lead_id": external_id, "mode": mode}

    async def rescore_lead(self, *, actor: OrgContext, lead_id: UUID) -> dict[str, Any]:
        """Re-runs 12-signal detection and 3-Axis AI Scoring on an existing SalesLead."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            dms = (
                await session.execute(select(LeadDecisionMaker).where(LeadDecisionMaker.lead_id == lead.id))
            ).scalars().all()
            signals = detect_buying_signals(
                text=f"{lead.company_name} {lead.notes} {lead.handoff_summary}",
                domain=lead.domain,
                current_erp=lead.current_erp,
                source_url=lead.source_url,
            )
            dm_dicts = [
                {
                    "domain_anchored": d.domain_anchored,
                    "verification_status": d.verification_status,
                    "confidence": d.confidence,
                }
                for d in dms
            ]
            scored = score_lead(
                sector=lead.sector,
                target_sector=lead.sector,
                country=lead.country,
                estimated_employees=lead.estimated_employees,
                branch_count=lead.branch_count,
                current_erp=lead.current_erp,
                signals=signals,
                decision_makers=dm_dicts,
            )
            lead.signals_json = signals
            lead.company_fit_pct = scored.company_fit_pct
            lead.buying_intent_pct = scored.buying_intent_pct
            lead.contact_confidence_pct = scored.contact_confidence_pct
            lead.total_score = scored.total_score
            lead.temperature = scored.temperature
            lead.hard_filter_failures_json = scored.hard_filter_failures

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                author_id=actor.user_id,
                author_name="AI 3-Axis Scorer",
                body=f"AI 3-Axis Rescore -> {scored.total_score}% ({scored.temperature})",
                message_type="ai_note",
            )
        return await self._base.get_lead(actor.org_id, lead_id)

    @staticmethod
    async def import_website_icp(website_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
        return await import_icp_from_website(website_url, transport=transport)

    @staticmethod
    async def check_domain_deliverability(email_or_domain: str, *, dns_lookup_fn: Any | None = None) -> dict[str, Any]:
        return await audit_domain_health(email_or_domain, dns_lookup_fn=dns_lookup_fn)

    @staticmethod
    def parse_csv(raw: str) -> list[str]:
        return _split_csv_list(raw)
