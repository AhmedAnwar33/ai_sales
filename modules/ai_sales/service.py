from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.config import get_settings
from framework.runtime.db import tenant_transaction
from framework.runtime.sequences import SequenceService
from framework.security.record_scope import RecordScopePolicy
from framework.security.service import AuthService
from modules.ai_sales.adapters import Email1to1Dispatcher, LinkedInAssistedAdapter, WhatsAppOptInAdapter
from modules.ai_sales.engine import (
    check_channel_compliance,
    classify_inbound_reply,
    detect_buying_signals,
    generate_icp_queries,
    lint_outreach_copy,
    score_lead,
    verify_decision_maker,
)
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesCampaign,
    SalesLead,
    SalesPDPLRecord,
)
from modules.ai_sales.providers import check_business_hours_window
from modules.ai_sales.settings_service import AISalesSettingsService

logger = structlog.get_logger(__name__)


def make_unsubscribe_token(*, org_id: UUID, lead_id: UUID, email: str, secret: str) -> str:
    """Create a tamper-proof HMAC-SHA256 RFC 8058 one-click unsubscribe token."""
    raw_payload = json.dumps(
        {"o": str(org_id), "l": str(lead_id), "e": email.strip().lower()},
        separators=(",", ":"),
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw_payload).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()[:24]
    return f"{b64}.{sig}"


def verify_unsubscribe_token(token: str, *, secret: str) -> tuple[UUID, UUID, str]:
    """Verify an RFC 8058 unsubscribe token in constant time and return (org_id, lead_id, email)."""
    parts = (token or "").strip().split(".")
    if len(parts) != 2:
        raise AppError("ai_sales.invalid_unsubscribe_token", status_code=400)
    b64, sig = parts
    expected = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected):
        raise AppError("ai_sales.invalid_unsubscribe_token", status_code=403)
    padded = b64 + "=" * (-len(b64) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        return UUID(str(data["o"])), UUID(str(data["l"])), str(data.get("e") or "").strip().lower()
    except Exception as exc:  # noqa: BLE001
        raise AppError("ai_sales.invalid_unsubscribe_token", status_code=400) from exc


class _OutreachDraftSchema(BaseModel):
    subject: str = Field(min_length=4, max_length=180)
    body: str = Field(min_length=20, max_length=2500)


_SECTOR_AR_LABELS: dict[str, str] = {
    "construction": "المقاولات والإنشاءات",
    "real_estate": "التطوير العقاري",
    "healthcare": "الرعاية الصحية",
    "manufacturing": "التصنيع والإنتاج",
    "logistics": "اللوجستيات والشحن",
    "retail": "التجزئة والتجارة",
    "car_rental": "تأجير وإدارة الأساطيل",
}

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


class AISalesService:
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

    # --- Steps 7–8: PDPL-Guarded Outreach & Inbound Reply Handling ---
    async def _draft_outreach_copy(
        self,
        *,
        actor: OrgContext,
        lead: dict[str, Any],
        evidence_refs: list[str],
        subject: str,
        body: str,
        secrets: dict[str, str],
    ) -> tuple[str, str, str]:
        if subject.strip() and body.strip():
            return subject.strip(), body.strip(), "manual"

        rag_snippets: list[str] = []
        if self._rag_service is not None:
            try:
                hits = await self._rag_service.hybrid_search(
                    org_id=actor.org_id,
                    role=actor.role,
                    query=f"{lead['sector']} {lead['company_name']} {lead['current_erp']}",
                    limit=2,
                    is_superadmin=actor.is_superadmin,
                )
                rag_snippets = [str(h.get("content") or "")[:240] for h in hits if h.get("content")]
            except Exception as exc:  # noqa: BLE001
                logger.warning("outreach_rag_lookup_failed", lead_id=str(lead.get("id")), error=str(exc))
                rag_snippets = []

        vault_gemini_key = (secrets.get("gemini_api_key") or "").strip()
        can_call_llm = self._llm_gateway is not None and self._llm_gateway.has_api_key(
            "fast", api_key=vault_gemini_key
        )
        if can_call_llm and self._llm_gateway is not None:
            try:
                rag_ctx = "\n".join(f"- {s}" for s in rag_snippets) if rag_snippets else "لا توجد مستندات إضافية."
                prompt = (
                    f"اكتب رسالة تواصل B2B عربية احترافية ومختصرة (50 إلى 110 كلمة، بدون أي روابط URL) "
                    f"إلى شركة {lead['company_name']} في قطاع {lead['sector']} ({lead['country']}).\n"
                    f"النظام الحالي: {lead['current_erp'] or 'الأنظمة التقليدية'}.\n"
                    f"الإشارات المرصودة: {', '.join(evidence_refs) or 'توسع ونمو'}.\n"
                    f"سياق شركتنا المعتمد (RAG):\n{rag_ctx}"
                )
                draft, _ = await self._llm_gateway.complete_structured(
                    [{"role": "user", "content": prompt}],
                    _OutreachDraftSchema,
                    org_id=actor.org_id,
                    model_alias="fast",
                    max_retries=1,
                    api_key=vault_gemini_key,
                )
                cand_subj = subject.strip() or draft.subject.strip()
                cand_body = body.strip() or draft.body.strip()
                if not lint_outreach_copy(cand_body, evidence_refs=evidence_refs, is_first_touch=True):
                    return cand_subj, cand_body, "litellm_rag"
            except Exception as exc:  # noqa: BLE001
                logger.warning("outreach_llm_draft_fallback", lead_id=str(lead.get("id")), error=str(exc))
        elif self._llm_gateway is not None:
            logger.debug("outreach_llm_draft_skipped_no_key", lead_id=str(lead.get("id")))

        sector_label = _SECTOR_AR_LABELS.get(str(lead.get("sector") or "").lower(), str(lead.get("sector") or "الأعمال"))
        rag_note = f" بناءً على خبراتنا الموثّقة ({rag_snippets[0][:90].strip()})." if rag_snippets else ""
        final_subject = subject.strip() or f"تحسين الكفاءة التشغيلية والربط المالي في {lead['company_name']}"
        final_body = body.strip() or (
            f"مرحباً فريق {lead['company_name']}، لاحظنا نمو أعمالكم في قطاع {sector_label} "
            f"واعتمادكم الحالي على {lead['current_erp'] or 'الأنظمة التقليدية'}. "
            f"نساعد الشركات في قطاع {sector_label} على توحيد العمليات والتقارير المالية والتنفيذية بدقة وسرعة عالية{rag_note} "
            f"هل يناسبكم اجتماع قصير لمدة عشر دقائق هذا الأسبوع لاستعراض نموذج عملي مناسب لشركتكم؟"
        )
        return final_subject, final_body, "sector_template"

    async def _enforce_email_guardrails(
        self,
        *,
        actor: OrgContext,
        tenant_cfg: dict[str, Any],
        now_utc: datetime | None,
    ) -> None:
        daily_cap = int(tenant_cfg.get("daily_email_cap") or 20)
        day_start = (now_utc or datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0)
        async with tenant_transaction(actor.org_id, self._sf) as session:
            sent_today = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(
                            OutreachMessage.direction == "outbound",
                            OutreachMessage.channel == "email",
                            OutreachMessage.status.in_(("sent", "dry_run_logged")),
                            OutreachMessage.created_at >= day_start,
                        )
                    )
                ).scalar_one()
                or 0
            )
        if sent_today >= daily_cap:
            raise AppError(
                "ai_sales.daily_email_cap_reached",
                status_code=429,
                params={"cap": daily_cap, "sent_today": sent_today},
            )

        if not bool(tenant_cfg.get("email_dry_run", True)):
            ok_win, reason = check_business_hours_window(
                now_utc,
                tz_name=str(tenant_cfg.get("timezone_name") or "Africa/Cairo"),
                start_hour=int(tenant_cfg.get("sending_start_hour") or 9),
                end_hour=int(tenant_cfg.get("sending_end_hour") or 17),
            )
            if not ok_win:
                raise AppError(
                    "ai_sales.outside_business_hours",
                    status_code=422,
                    params={"detail": reason},
                )

    async def _dispatch_outreach_channel(
        self,
        *,
        channel: str,
        lead: dict[str, Any],
        subject: str,
        body: str,
        tenant_cfg: dict[str, Any],
        secrets: dict[str, str],
    ) -> dict[str, Any]:
        if channel == "email":
            recipient = next(
                (str(dm.get("official_email") or "").strip() for dm in lead["decision_makers"] if "@" in str(dm.get("official_email") or "")),
                f"contact@{lead['domain']}" if lead.get("domain") else "",
            )
            is_dry_run = bool(tenant_cfg.get("email_dry_run", True))
            if not is_dry_run and not recipient:
                raise AppError("ai_sales.missing_recipient_email", status_code=422)
            dispatcher = Email1to1Dispatcher(
                smtp_host=str(secrets.get("smtp_host") or ""),
                smtp_port=int(tenant_cfg.get("smtp_port") or 587),
                smtp_user=str(secrets.get("smtp_user") or ""),
                smtp_password=str(secrets.get("smtp_password") or ""),
                from_email=str(secrets.get("smtp_from_email") or "sales@example.local"),
                dry_run=is_dry_run,
                smtp_factory=self._smtp_factory,
            )
            cfg = get_settings()
            unsub_tok = make_unsubscribe_token(
                org_id=UUID(str(lead["org_id"])),
                lead_id=UUID(str(lead["id"])),
                email=recipient or "dry-run@example.local",
                secret=cfg.jwt_secret,
            )
            base_url = str((tenant_cfg.get("company_profile") or {}).get("public_base_url") or "").rstrip("/")
            if not base_url:
                base_url = f"http://{cfg.app_host}:{cfg.app_port}"
            unsub_url = f"{base_url}/public/ai-sales/unsubscribe/{unsub_tok}"
            prior_msg_id = next(
                (
                    str(m.get("classification_reason") or "").strip()
                    for m in lead.get("outreach_messages", [])
                    if m.get("direction") == "outbound" and str(m.get("classification_reason") or "").startswith("<")
                ),
                "",
            )
            return await dispatcher.send(
                to_email=recipient or "dry-run@example.local",
                subject=subject,
                body_text=body,
                unsubscribe_url=unsub_url,
                in_reply_to=prior_msg_id,
            )
        if channel == "linkedin":
            return await LinkedInAssistedAdapter().send(to_profile=str(lead.get("domain") or ""), body_text=body)
        if channel == "whatsapp":
            has_optin = any(dm.get("whatsapp_opt_in") for dm in lead["decision_makers"])
            phone = next(
                (str(dm.get("phone") or "").strip() for dm in lead["decision_makers"] if dm.get("phone")),
                "",
            )
            return await WhatsAppOptInAdapter(
                access_token=str(secrets.get("whatsapp_token") or ""),
                phone_number_id=str(secrets.get("whatsapp_phone_number_id") or ""),
                transport=self._http_transport,
            ).send(
                phone=phone,
                body_text=body,
                consent_verified=has_optin,
            )
        return {"status": "dry_run_logged", "channel": channel}

    async def send_outreach(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        channel: str = "email",
        subject: str = "",
        body: str = "",
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        has_wa_optin = any(dm.get("whatsapp_opt_in") for dm in lead["decision_makers"])
        compliance_errors = check_channel_compliance(
            channel=channel, suppressed=lead["suppressed"], whatsapp_opt_in=has_wa_optin
        )
        if compliance_errors:
            raise AppError(
                "ai_sales.pdpl_blocked",
                status_code=422,
                params={"fields": [{"field": "channel", "message": ", ".join(compliance_errors)}]},
            )

        settings_svc = AISalesSettingsService(self._sf)
        tenant_cfg = await settings_svc.get_settings(actor.org_id, self._auth_service)
        secrets = await settings_svc.load_provider_secrets(actor.org_id, self._auth_service)

        if channel == "email":
            await self._enforce_email_guardrails(actor=actor, tenant_cfg=tenant_cfg, now_utc=now_utc)

        evidence_refs = [str(s.get("code")) for s in lead["signals"]]
        final_subject, final_body, draft_source = await self._draft_outreach_copy(
            actor=actor,
            lead=lead,
            evidence_refs=evidence_refs,
            subject=subject,
            body=body,
            secrets=secrets,
        )
        linter_errors = lint_outreach_copy(final_body, evidence_refs=evidence_refs, is_first_touch=True)
        if linter_errors:
            raise AppError(
                "ai_sales.copy_linter_failed",
                status_code=422,
                params={"fields": [{"field": "body", "message": ", ".join(linter_errors)}]},
            )

        dispatch_error: Exception | None = None
        try:
            dispatch_res = await self._dispatch_outreach_channel(
                channel=channel,
                lead=lead,
                subject=final_subject,
                body=final_body,
                tenant_cfg=tenant_cfg,
                secrets=secrets,
            )
            persisted_status = str(dispatch_res.get("status") or "dry_run_logged")
        except AppError:
            raise
        except Exception as exc:
            dispatch_error = exc
            persisted_status = "failed"

        async with tenant_transaction(actor.org_id, self._sf) as session:
            msg = OutreachMessage(
                org_id=actor.org_id,
                lead_id=lead_id,
                direction="outbound",
                channel=channel,
                subject=final_subject,
                body=final_body,
                status=persisted_status,
                evidence_refs_json=evidence_refs,
                linter_errors_json=[str(dispatch_error)] if dispatch_error else [],
            )
            session.add(msg)
            if persisted_status == "sent":
                lead_row = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
                if lead_row.stage in {"discovered", "enriched", "scored"}:
                    lead_row.stage = "outreach_sent"
            await session.flush()
            out = self._serialize_outreach(msg)
            out["draft_source"] = draft_source

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                body=f"Outreach ({channel}) -> {persisted_status} [{draft_source}] — Evidence: {', '.join(evidence_refs)}",
                message_type="ai_note",
                author_id=actor.user_id,
                author_name="AI Sales Outreach",
            )
        if dispatch_error is not None:
            raise AppError(
                "ai_sales.smtp_send_failed",
                status_code=502,
                params={"detail": str(dispatch_error), "message_id": out["id"]},
            ) from dispatch_error
        return out

    async def process_inbound_reply(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        body: str,
        channel: str = "email",
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        cls_res = classify_inbound_reply(body, estimated_employees=lead["estimated_employees"])
        intent = cls_res["intent"]
        hitl_thread_id = ""

        if cls_res["requires_hitl"] and self._agent_runtime is not None:
            run = await self._agent_runtime.start_run(
                org_id=actor.org_id,
                user_id=actor.user_id,
                graph_name="ai_sales_reply_hitl",
                payload={"lead_id": str(lead_id), "company_name": lead["company_name"], "intent": intent, "reply": body},
            )
            hitl_thread_id = run["thread_id"]

        msg_status = "suppressed" if intent == "suppression" else ("blocked" if intent == "prompt_injection" else "replied")
        async with tenant_transaction(actor.org_id, self._sf) as session:
            msg = OutreachMessage(
                org_id=actor.org_id,
                lead_id=lead_id,
                direction="inbound",
                channel=channel,
                subject=f"Inbound Reply ({intent})",
                body=body.strip(),
                status=msg_status,
                hitl_thread_id=hitl_thread_id,
            )
            session.add(msg)
            lead_row = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            if intent == "suppression":
                lead_row.suppressed = True
                lead_row.suppression_reason = cls_res["reason"]
                lead_row.stage = "disqualified"
                lead_row.temperature = "disqualified"
            elif intent == "positive_interest":
                lead_row.stage = "interested"
                lead_row.temperature = "hot"
            elif intent != "prompt_injection":
                lead_row.stage = "replied"
            await session.flush()
            out = self._serialize_outreach(msg)

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                body=f"Inbound reply classified as '{intent}' ({cls_res['reason']})" + (f" | HITL: {hitl_thread_id}" if hitl_thread_id else ""),
                message_type="ai_note",
                author_name="AI Reply Classifier",
            )
        if self._bus is not None and intent == "positive_interest":
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.lead_interested",
                    org_id=actor.org_id,
                    payload={"model": "ai_sales.lead", "record_id": str(lead_id), "company_name": lead["company_name"]},
                )
            )
        return {"message": out, "classification": cls_res, "hitl_thread_id": hitl_thread_id}

    # --- Step 10: Human Sales Rep Handoff ---
    async def process_one_click_unsubscribe(self, token: str, *, secret: str | None = None) -> dict[str, Any]:
        """Verify RFC 8058 token and immediately enforce PDPL suppression on the lead & contact."""
        active_secret = secret or get_settings().jwt_secret
        org_id, lead_id, email_addr = verify_unsubscribe_token(token, secret=active_secret)
        company_name = ""
        async with tenant_transaction(org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is not None:
                company_name = lead.company_name
                lead.suppressed = True
                lead.suppression_reason = "unsubscribe_one_click"
                lead.stage = "disqualified"
            if email_addr:
                existing = (
                    await session.execute(
                        select(SalesPDPLRecord)
                        .where(SalesPDPLRecord.contact_identifier == email_addr, SalesPDPLRecord.channel == "email")
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        SalesPDPLRecord(
                            org_id=org_id,
                            contact_identifier=email_addr,
                            channel="email",
                            status="suppressed",
                            reason="RFC 8058 one-click unsubscribe",
                        )
                    )
                else:
                    existing.status = "suppressed"
                    existing.reason = "RFC 8058 one-click unsubscribe"

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                author_id=None,
                author_name="PDPL Guard (RFC 8058)",
                body=f"One-click unsubscribe honored for {email_addr}; lead suppressed permanently.",
                message_type="ai_note",
            )
        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.unsubscribe_one_click",
                    org_id=org_id,
                    payload={"lead_id": str(lead_id), "email": email_addr, "company_name": company_name},
                )
            )
        return {"unsubscribed": True, "lead_id": str(lead_id), "email": email_addr, "company_name": company_name}

    async def handoff_to_human(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        owner_id: UUID | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        if lead["suppressed"]:
            raise AppError("ai_sales.cannot_handoff_suppressed", status_code=422)

        dm_names = ", ".join(f"{d['full_name']} ({d['job_title']})" for d in lead["decision_makers"]) or "None"
        brief = summary.strip() or (
            f"Opportunity Handoff — {lead['code']} | {lead['company_name']} "
            f"(Score: {lead['total_score']}% | Fit: {lead['company_fit_pct']}% | Intent: {lead['buying_intent_pct']}% | "
            f"Contact: {lead['contact_confidence_pct']}%) | Decision Makers: {dm_names}"
        )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            rec.stage = "handed_off"
            rec.handoff_summary = brief
            if owner_id is not None:
                rec.owner_id = owner_id
            elif rec.owner_id is None:
                rec.owner_id = actor.user_id
            await session.flush()
            await session.refresh(rec, attribute_names=["owner", "decision_maker_ids", "outreach_ids"])
            payload = self._serialize_lead(rec)

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=payload["id"],
                body=brief,
                message_type="ai_note",
                author_id=actor.user_id,
                author_name="AI Opportunity Handoff",
            )
        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.opportunity_handed_off",
                    org_id=actor.org_id,
                    payload={
                        "model": "ai_sales.lead",
                        "record_id": payload["id"],
                        "lead_id": payload["id"],
                        "company_name": payload["company_name"],
                        "owner_id": payload["owner_id"],
                        "total_score": payload["total_score"],
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload
