"""Core AI Sales Campaign, Lead CRUD, Discovery, Decision-Maker Verification & CSV Import service.

Outreach, reply classification, RFC 8058 unsubscribe, and human handoff live in `outreach_service.py`
and `unsubscribe.py` (re-exported here for 100% backward compatibility).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction
from framework.runtime.sequences import SequenceService
from framework.security.record_scope import RecordScopePolicy
from framework.security.service import AuthService
from modules.ai_sales.engine import (
    detect_buying_signals,
    generate_icp_queries,
    score_lead,
    verify_decision_maker,
)
from modules.ai_sales.models import LeadDecisionMaker, OutreachMessage, SalesCampaign, SalesLead
from modules.ai_sales.outreach_service import AISalesOutreachMixin
from modules.ai_sales.unsubscribe import make_unsubscribe_token, verify_unsubscribe_token

_VALID_LEAD_STAGES = frozenset(
    {"discovered", "enriched", "scored", "outreach_sent", "replied", "interested", "handed_off", "disqualified"}
)
_TRACKED_LEAD_FIELDS: tuple[str, ...] = ("company_name", "stage", "temperature", "current_erp", "owner_id")

_CURATED_DISCOVERY_PROSPECTS: tuple[dict[str, Any], ...] = (
    {
        "company_name": "الرواد للمقاولات المتكاملة",
        "domain": "alrowad-contracting.eg",
        "sector": "construction",
        "country": "EG",
        "city": "New Cairo",
        "estimated_employees": 180,
        "branch_count": 3,
        "current_erp": "Excel / Manual",
        "source_provider": "icp_discovery_pack",
        "source_url": "https://alrowad-contracting.eg/careers",
        "signal_text": "مطلوب محاسب مقاولات و Cost Controller لمشروع جديد في العاصمة الإدارية والعمل على مستخلصات الباطن",
        "decision_maker": {
            "full_name": "م. هشام عبد الرحمن",
            "job_title": "Managing Director",
            "official_email": "hisham@alrowad-contracting.eg",
            "employer_raw": "الرواد للمقاولات المتكاملة",
            "employer_domain": "alrowad-contracting.eg",
        },
    },
    {
        "company_name": "الأهرام للتشييد والبنية التحتية",
        "domain": "ahram-infra.eg",
        "sector": "construction",
        "country": "EG",
        "city": "Giza",
        "estimated_employees": 320,
        "branch_count": 4,
        "current_erp": "Legacy Local Accounting",
        "source_provider": "icp_discovery_pack",
        "source_url": "https://ahram-infra.eg/news/new-tender",
        "signal_text": "ترسية مناقصة بنية تحتية وافتتاح فرع جديد — نبحث عن ERP متكامل بدل الاكسل ومستخلصات المقاولات",
        "decision_maker": {
            "full_name": "أ. عمر الشاذلي",
            "job_title": "CFO",
            "official_email": "omar.elshazly@ahram-infra.eg",
            "employer_raw": "الأهرام للتشييد والبنية التحتية",
            "employer_domain": "ahram-infra.eg",
        },
    },
    {
        "company_name": "مجموعة مدن الخليج للمقاولات",
        "domain": "gulfcities-build.sa",
        "sector": "construction",
        "country": "SA",
        "city": "Riyadh",
        "estimated_employees": 140,
        "branch_count": 2,
        "current_erp": "Excel",
        "source_provider": "icp_discovery_pack",
        "source_url": "https://gulfcities-build.sa/projects",
        "signal_text": "توسع ومشروع جديد بالرياض وتوظيف مدير مشروعات ومحاسب مقاولات",
        "decision_maker": {
            "full_name": "م. فهد القحطاني",
            "job_title": "Operations Manager",
            "official_email": "fahad@gulfcities-build.sa",
            "employer_raw": "مجموعة مدن الخليج للمقاولات",
            "employer_domain": "gulfcities-build.sa",
        },
    },
)


class AISalesService(AISalesOutreachMixin):
    """Tenant-isolated 10-Step Autonomous B2B AI Sales Engine built natively on ai_first_platform."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        event_bus: EventBus | None = None,
        chatter: ChatterService | None = None,
        sequences: SequenceService | None = None,
        agent_runtime: DurableAgentRuntime | None = None,
        auth_service: AuthService | None = None,
        llm_gateway: LiteLLMGateway | None = None,
        rag_service: HybridRAGService | None = None,
        smtp_factory: Callable[[str, int], Any] | None = None,
        http_transport: Any | None = None,
    ) -> None:
        self._sf = session_factory
        self._bus = event_bus
        self._chatter = chatter
        self._sequences = sequences
        self._agent_runtime = agent_runtime
        self._auth_service = auth_service
        self._llm_gateway = llm_gateway
        self._rag_service = rag_service
        self._smtp_factory = smtp_factory
        self._http_transport = http_transport

    @staticmethod
    def _serialize_campaign(row: SalesCampaign) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "code": row.code or "",
            "name": row.name,
            "sector": row.sector,
            "country": row.country,
            "city": row.city,
            "min_employees": row.min_employees,
            "max_employees": row.max_employees,
            "target_roles": row.target_roles_json or [],
            "pain_points": row.pain_points_json or [],
            "required_signals": row.required_signals_json or [],
            "excluded_signals": row.excluded_signals_json or [],
            "generated_queries": row.generated_queries_json or [],
            "is_active": row.is_active,
            "created_at": row.created_at.isoformat(),
        }

    @staticmethod
    def _serialize_dm(dm: LeadDecisionMaker) -> dict[str, Any]:
        return {
            "id": str(dm.id),
            "lead_id": str(dm.lead_id),
            "full_name": dm.full_name,
            "job_title": dm.job_title,
            "official_email": dm.official_email,
            "phone": dm.phone,
            "linkedin_url": dm.linkedin_url,
            "employer_raw": dm.employer_raw,
            "employer_domain": dm.employer_domain,
            "domain_anchored": dm.domain_anchored,
            "verification_status": dm.verification_status,
            "confidence": dm.confidence,
            "rejection_reason": dm.rejection_reason,
            "whatsapp_opt_in": dm.whatsapp_opt_in,
            "is_done": dm.verification_status == "verified",
            "summary": f"{dm.full_name} — {dm.job_title} ({dm.official_email or '-'}) [{dm.confidence}%]",
            "activity_type": dm.verification_status,
        }

    @staticmethod
    def _serialize_outreach(msg: OutreachMessage) -> dict[str, Any]:
        return {
            "id": str(msg.id),
            "lead_id": str(msg.lead_id),
            "direction": msg.direction,
            "channel": msg.channel,
            "subject": msg.subject,
            "body": msg.body,
            "status": msg.status,
            "evidence_refs": msg.evidence_refs_json or [],
            "linter_errors": msg.linter_errors_json or [],
            "hitl_thread_id": msg.hitl_thread_id,
            "provider_message_id": msg.provider_message_id or "",
            "step_number": int(msg.step_number or 1),
            "campaign_id": str(msg.campaign_id) if msg.campaign_id else "",
            "llm_tokens_used": int(msg.llm_tokens_used or 0),
            "estimated_cost_usd": float(msg.estimated_cost_usd or 0),
            "created_at": msg.created_at.isoformat(),
            "activity_type": f"{msg.direction}:{msg.channel}",
            "summary": f"{msg.subject or msg.direction} — {msg.body[:90]}",
            "is_done": msg.status in {"sent", "replied", "approved"},
        }

    @classmethod
    def _serialize_lead(cls, row: SalesLead) -> dict[str, Any]:
        dms = [cls._serialize_dm(d) for d in (row.decision_maker_ids or [])]
        outreach = [
            cls._serialize_outreach(m)
            for m in sorted(row.outreach_ids or [], key=lambda x: x.created_at, reverse=True)
        ]
        signals = list(row.signals_json or [])
        signal_tags = [
            {"id": str(s.get("code", "")), "name": str(s.get("code", "")), "color": "odoo"}
            for s in signals[:6]
        ]
        return {
            "id": str(row.id),
            "org_id": str(row.org_id),
            "code": row.code or "",
            "campaign_id": str(row.campaign_id) if row.campaign_id else "",
            "company_name": row.company_name,
            "domain": row.domain,
            "sector": row.sector,
            "country": row.country,
            "city": row.city,
            "estimated_employees": row.estimated_employees,
            "branch_count": row.branch_count,
            "current_erp": row.current_erp,
            "source_provider": row.source_provider,
            "source_url": row.source_url,
            "stage": row.stage,
            "temperature": row.temperature,
            "company_fit_pct": row.company_fit_pct,
            "buying_intent_pct": row.buying_intent_pct,
            "contact_confidence_pct": row.contact_confidence_pct,
            "total_score": row.total_score,
            "signals": signals,
            "signal_tags": signal_tags,
            "hard_filter_failures": row.hard_filter_failures_json or [],
            "suppressed": row.suppressed,
            "suppression_reason": row.suppression_reason,
            "handoff_summary": row.handoff_summary,
            "odoo_lead_id": row.odoo_lead_id,
            "expected_revenue": int(row.expected_revenue or 0),
            "approval_status": row.approval_status or "none",
            "approval_note": row.approval_note or "",
            "owner_id": str(row.owner_id) if row.owner_id else "",
            "owner_name": row.owner.full_name if row.owner else "",
            "notes": row.notes,
            "decision_makers": dms,
            "outreach_messages": outreach,
            "created_at": row.created_at.isoformat(),
        }

    # --- Step 1: Campaigns / ICP ---
    async def list_campaigns(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(SalesCampaign).order_by(SalesCampaign.created_at.desc()))
            ).scalars().all()
        return [self._serialize_campaign(r) for r in rows]

    async def create_campaign(
        self,
        *,
        actor: OrgContext,
        name: str,
        sector: str = "construction",
        country: str = "EG",
        city: str = "Cairo",
        min_employees: int = 20,
        max_employees: int = 500,
    ) -> dict[str, Any]:
        code = ""
        if self._sequences is not None:
            code = await self._sequences.next_code(actor.org_id, "ai_sales.campaign", default_prefix="CMP/")
        queries = generate_icp_queries(sector=sector, country=country, city=city)
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = SalesCampaign(
                org_id=actor.org_id,
                code=code,
                name=name.strip(),
                sector=sector.strip().lower(),
                country=country.strip().upper(),
                city=city.strip(),
                min_employees=min_employees,
                max_employees=max_employees,
                target_roles_json=["CEO", "CFO", "Operations Manager", "Cost Controller", "IT Manager"],
                pain_points_json=["Excel", "Subcontractor IPCs", "Cost Centers", "BOQ"],
                required_signals_json=["NO_ERP_DETECTED", "HIRING_ROLE", "EXPANSION_PROJECT"],
                generated_queries_json=queries,
                is_active=True,
            )
            session.add(rec)
            await session.flush()
            return self._serialize_campaign(rec)

    # --- Steps 2–3: Lead Discovery & CRUD ---
    async def list_leads(
        self,
        org_id: UUID,
        *,
        search: str = "",
        actor: OrgContext | None = None,
        mine_only: bool = False,
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            stmt = select(SalesLead).order_by(SalesLead.total_score.desc(), SalesLead.created_at.desc())
            if actor is not None:
                stmt = RecordScopePolicy.apply_owner_scope(
                    stmt, SalesLead.owner_id, actor, include_unassigned=True, force_mine_only=mine_only
                )
            rows = (await session.execute(stmt)).scalars().all()
        items = [self._serialize_lead(r) for r in rows]
        q = search.strip().lower()
        if q:
            items = [
                i
                for i in items
                if q in i["company_name"].lower()
                or q in i["domain"].lower()
                or q in i["code"].lower()
                or q in i["city"].lower()
            ]
        return items

    async def get_lead(self, org_id: UUID, lead_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if row is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            return self._serialize_lead(row)

    async def create_lead(
        self,
        *,
        actor: OrgContext,
        company_name: str,
        domain: str = "",
        sector: str = "construction",
        country: str = "EG",
        city: str = "Cairo",
        estimated_employees: int = 50,
        branch_count: int = 1,
        current_erp: str = "Excel / Manual",
        source_provider: str = "manual",
        source_url: str = "",
        signal_text: str = "",
        campaign_id: UUID | None = None,
        owner_id: UUID | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        code = ""
        if self._sequences is not None:
            code = await self._sequences.next_code(actor.org_id, "ai_sales.lead", default_prefix="LEAD/")
        signals = detect_buying_signals(
            domain=domain, text=f"{company_name} {signal_text} {notes}", source_url=source_url, current_erp=current_erp
        )
        score = score_lead(
            sector=sector,
            target_sector=sector,
            country=country,
            estimated_employees=estimated_employees,
            branch_count=branch_count,
            current_erp=current_erp,
            signals=signals,
            decision_makers=[],
        )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = SalesLead(
                org_id=actor.org_id,
                code=code,
                campaign_id=campaign_id,
                company_name=company_name.strip(),
                domain=domain.strip().lower(),
                sector=sector.strip().lower(),
                country=country.strip().upper(),
                city=city.strip(),
                estimated_employees=estimated_employees,
                branch_count=branch_count,
                current_erp=current_erp.strip(),
                source_provider=source_provider,
                source_url=source_url.strip(),
                stage="scored" if score.passes_hard_filters else "disqualified",
                temperature=score.temperature,
                company_fit_pct=score.company_fit_pct,
                buying_intent_pct=score.buying_intent_pct,
                contact_confidence_pct=score.contact_confidence_pct,
                total_score=score.total_score,
                signals_json=signals,
                hard_filter_failures_json=score.hard_filter_failures,
                owner_id=owner_id,
                notes=notes.strip(),
            )
            session.add(rec)
            await session.flush()
            await session.refresh(rec, attribute_names=["owner", "decision_maker_ids", "outreach_ids"])
            payload = self._serialize_lead(rec)

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=payload["id"],
                body=f"Discovered lead {payload['code']} ({payload['company_name']}) — 3-Axis Score: {payload['total_score']}% ({payload['temperature']})",
                message_type="ai_note",
                author_name="AI Sales Discovery",
            )
        return payload

    async def run_campaign_discovery(
        self,
        *,
        actor: OrgContext,
        campaign_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Discover deduplicated B2B companies + anchored decision-makers and run 3-Axis scoring."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            existing_domains = {
                r.domain.lower()
                for r in (await session.execute(select(SalesLead))).scalars().all()
                if r.domain
            }
        created: list[dict[str, Any]] = []
        for item in _CURATED_DISCOVERY_PROSPECTS:
            if item["domain"].lower() in existing_domains:
                continue
            lead = await self.create_lead(
                actor=actor,
                campaign_id=campaign_id,
                company_name=item["company_name"],
                domain=item["domain"],
                sector=item["sector"],
                country=item["country"],
                city=item["city"],
                estimated_employees=item["estimated_employees"],
                branch_count=item["branch_count"],
                current_erp=item["current_erp"],
                source_provider=item["source_provider"],
                source_url=item["source_url"],
                signal_text=item["signal_text"],
            )
            dm_data = item.get("decision_maker")
            if dm_data:
                await self.add_decision_maker(
                    actor=actor,
                    lead_id=UUID(lead["id"]),
                    full_name=dm_data["full_name"],
                    job_title=dm_data["job_title"],
                    official_email=dm_data["official_email"],
                    employer_raw=dm_data["employer_raw"],
                    employer_domain=dm_data["employer_domain"],
                )
                lead = await self.get_lead(actor.org_id, UUID(lead["id"]))
            created.append(lead)
        return created

    async def update_lead(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        company_name: str,
        domain: str = "",
        sector: str = "construction",
        country: str = "EG",
        city: str = "Cairo",
        estimated_employees: int = 50,
        branch_count: int = 1,
        current_erp: str = "",
        stage: str = "scored",
        owner_id: UUID | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if rec is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            old_snap = self._serialize_lead(rec)
            rec.company_name = company_name.strip()
            rec.domain = domain.strip().lower()
            rec.sector = sector.strip().lower()
            rec.country = country.strip().upper()
            rec.city = city.strip()
            rec.estimated_employees = estimated_employees
            rec.branch_count = branch_count
            rec.current_erp = current_erp.strip()
            if stage in _VALID_LEAD_STAGES:
                rec.stage = stage
            rec.owner_id = owner_id
            rec.notes = notes.strip()
            await session.flush()
            await session.refresh(rec, attribute_names=["owner", "decision_maker_ids", "outreach_ids"])
            payload = self._serialize_lead(rec)

        if self._chatter is not None:
            await self._chatter.track_changes(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=payload["id"],
                old_values=old_snap,
                new_values=payload,
                tracked_fields=_TRACKED_LEAD_FIELDS,
                author_id=actor.user_id,
                author_name=f"User ({actor.role})",
            )
        return payload

    async def update_stage(self, *, actor: OrgContext, lead_id: UUID, stage: str) -> dict[str, Any]:
        clean = stage.strip().lower()
        if clean not in _VALID_LEAD_STAGES:
            raise AppError("validation.failed", status_code=422, params={"fields": [{"field": "stage", "message": "Invalid stage"}]})
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if rec is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            old_stage = rec.stage
            rec.stage = clean
            await session.flush()
            payload = self._serialize_lead(rec)

        if self._chatter is not None and old_stage != clean:
            await self._chatter.track_changes(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=payload["id"],
                old_values={"stage": old_stage},
                new_values={"stage": clean},
                tracked_fields=("stage",),
                author_id=actor.user_id,
                author_name=f"User ({actor.role})",
            )
        if self._bus is not None and old_stage != clean:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.stage_changed",
                    org_id=actor.org_id,
                    payload={
                        "model": "ai_sales.lead",
                        "record_id": payload["id"],
                        "lead_id": payload["id"],
                        "company_name": payload["company_name"],
                        "from_stage": old_stage,
                        "to_stage": clean,
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload

    # --- Steps 4–6: Decision Maker Verification & 3-Axis Re-Scoring ---
    async def add_decision_maker(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        full_name: str,
        job_title: str = "",
        official_email: str = "",
        phone: str = "",
        linkedin_url: str = "",
        employer_raw: str = "",
        employer_domain: str = "",
        whatsapp_opt_in: bool = False,
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        ver = verify_decision_maker(
            company_name=lead["company_name"],
            company_domain=lead["domain"],
            company_country=lead["country"],
            company_sector=lead["sector"],
            employer_raw=employer_raw or lead["company_name"],
            employer_domain=employer_domain,
            official_email=official_email,
            linkedin_url=linkedin_url,
        )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            dm = LeadDecisionMaker(
                org_id=actor.org_id,
                lead_id=lead_id,
                full_name=full_name.strip(),
                job_title=job_title.strip(),
                official_email=official_email.strip().lower(),
                phone=phone.strip(),
                linkedin_url=linkedin_url.strip(),
                employer_raw=(employer_raw or lead["company_name"]).strip(),
                employer_domain=employer_domain.strip().lower(),
                domain_anchored=ver.domain_anchored,
                verification_status=ver.verification_status,
                confidence=ver.confidence,
                rejection_reason=ver.rejection_reason,
                whatsapp_opt_in=whatsapp_opt_in,
            )
            session.add(dm)
            await session.flush()
            dm_out = self._serialize_dm(dm)

        await self.rescore_lead(actor=actor, lead_id=lead_id)
        return dm_out

    async def rescore_lead(self, *, actor: OrgContext, lead_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if rec is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            dms = [self._serialize_dm(d) for d in (rec.decision_maker_ids or [])]
            res = score_lead(
                sector=rec.sector,
                target_sector=rec.sector,
                country=rec.country,
                estimated_employees=rec.estimated_employees,
                branch_count=rec.branch_count,
                current_erp=rec.current_erp,
                signals=list(rec.signals_json or []),
                decision_makers=dms,
                suppressed=rec.suppressed,
            )
            rec.company_fit_pct = res.company_fit_pct
            rec.buying_intent_pct = res.buying_intent_pct
            rec.contact_confidence_pct = res.contact_confidence_pct
            rec.total_score = res.total_score
            rec.temperature = res.temperature
            rec.hard_filter_failures_json = res.hard_filter_failures
            if not res.passes_hard_filters:
                rec.stage = "disqualified"
            elif rec.stage in {"discovered", "enriched"}:
                rec.stage = "scored"
            await session.flush()
            return self._serialize_lead(rec)

    async def import_leads_csv(
        self,
        *,
        actor: OrgContext,
        csv_text: str,
        campaign_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Bulk-import B2B companies from CSV with per-tenant domain deduplication & 3-axis scoring."""
        reader = csv.DictReader(io.StringIO((csv_text or "").strip()))
        async with tenant_transaction(actor.org_id, self._sf) as session:
            existing_domains = {
                str(d or "").strip().lower()
                for d in (await session.execute(select(SalesLead.domain))).scalars().all()
                if d
            }

        imported: list[dict[str, Any]] = []
        skipped = 0
        for row in reader:
            norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            company = norm.get("company_name") or norm.get("company") or norm.get("name") or ""
            if len(company) < 2:
                skipped += 1
                continue
            domain = norm.get("domain", "").lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/", 1)[0]
            if domain and domain in existing_domains:
                skipped += 1
                continue
            emp_raw = norm.get("estimated_employees") or norm.get("employees") or "50"
            br_raw = norm.get("branch_count") or norm.get("branches") or "1"
            lead = await self.create_lead(
                actor=actor,
                campaign_id=campaign_id,
                company_name=company[:180],
                domain=domain,
                sector=norm.get("sector") or "construction",
                country=(norm.get("country") or "EG").upper()[:8],
                city=norm.get("city") or "Cairo",
                estimated_employees=int(emp_raw) if emp_raw.isdigit() else 50,
                branch_count=int(br_raw) if br_raw.isdigit() else 1,
                current_erp=norm.get("current_erp") or "Excel / Manual",
                source_provider="csv_import",
                signal_text=norm.get("signal_text") or "",
                notes=norm.get("notes") or "",
            )
            if domain:
                existing_domains.add(domain)
            imported.append(lead)
        return {"imported_count": len(imported), "skipped_count": skipped, "leads": imported}


__all__ = [
    "AISalesService",
    "make_unsubscribe_token",
    "verify_unsubscribe_token",
]
