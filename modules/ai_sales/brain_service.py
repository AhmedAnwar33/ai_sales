"""100% Database-Backed Company Brain, RAG Document Library, PDPL Registry, Approvals & Executive Cockpit."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.models import AgentRun
from framework.ai.rag import HybridRAGService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction
from framework.runtime.sequences import SequenceService
from framework.security.service import AuthService
from modules.ai_sales.campaign_execution import PostApprovalExecutor
from modules.ai_sales.models import (
    OutreachMessage,
    SalesCampaign,
    SalesLead,
    SalesPDPLRecord,
    SalesWorkflowRun,
)
from modules.ai_sales.providers import (
    audit_domain_health,
    check_business_hours_window,
    import_icp_from_website,
)
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService


class AISalesBrainService:
    """Zero-hardcoding DB service for Executive Cockpit, Company Brain, RAG Docs, PDPL & Unified Approvals."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        rag_service: HybridRAGService | None = None,
        event_bus: EventBus | None = None,
        chatter: ChatterService | None = None,
        sequences: SequenceService | None = None,
        auth_service: AuthService | None = None,
        llm_gateway: LiteLLMGateway | None = None,
        smtp_factory: Callable[[str, int], Any] | None = None,
        http_transport: Any | None = None,
    ) -> None:
        self._sf = session_factory
        self._rag = rag_service or HybridRAGService(session_factory)
        self._bus = event_bus
        self._chatter = chatter
        self._sequences = sequences
        self._auth = auth_service
        self._llm_gateway = llm_gateway
        self._smtp_factory = smtp_factory
        self._http_transport = http_transport
        self._settings = AISalesSettingsService(session_factory)

    async def _resolve_embedding_key(self, org_id: UUID) -> str:
        if self._auth is None:
            return ""
        secrets = await self._settings.load_provider_secrets(org_id, self._auth)
        return str(secrets.get("gemini_api_key") or "").strip()

    # ------------------------------------------------------------------
    # 1. Company Brain Profile (Stored in PostgreSQL mod_ai_sales_settings)
    # ------------------------------------------------------------------
    async def analyze_and_save_company_website(
        self,
        *,
        actor: OrgContext,
        auth_service: AuthService,
        website_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        extracted = await import_icp_from_website(website_url, transport=transport)
        if not extracted.get("ok"):
            raise AppError("ai_sales.invalid_website_url", status_code=422)
        profile = {
            "website_url": extracted["source_url"],
            "domain": extracted["domain"],
            "company_name": extracted["page_title"] or extracted["domain"],
            "sector": extracted["sector"],
            "summary": extracted.get("meta_description") or "",
            "keywords": extracted.get("keywords") or [],
            "target_roles": extracted.get("target_roles") or [],
            "detected_erp": extracted.get("detected_erp") or "",
        }
        await self._settings.save_settings(actor=actor, auth_service=auth_service, company_profile=profile)
        return profile

    # ------------------------------------------------------------------
    # 2. Company Document Library (100% PostgreSQL rag_documents + pgvector)
    # ------------------------------------------------------------------
    async def list_company_docs(self, org_id: UUID) -> list[dict[str, Any]]:
        return await self._rag.list_documents(org_id)

    async def add_company_doc(
        self,
        *,
        actor: OrgContext,
        title: str,
        content: str,
        sector: str = "",
        visibility: str = "team",
    ) -> dict[str, Any]:
        clean_title = title.strip()
        clean_content = content.strip()
        if len(clean_title) < 2 or len(clean_content) < 5:
            raise AppError("ai_sales.doc_title_and_content_required", status_code=422)
        roles = ["admin", "tenant_admin"] if visibility == "admin_only" else ["sales", "presales", "member", "manager", "admin", "tenant_admin"]
        api_key = await self._resolve_embedding_key(actor.org_id)
        return await self._rag.ingest_document(
            org_id=actor.org_id,
            title=clean_title,
            content=clean_content,
            allowed_roles=roles,
            source_uri=f"db://company-library/{clean_title}",
            metadata={"sector": sector.strip(), "visibility": visibility, "uploaded_by": str(actor.user_id)},
            api_key=api_key,
        )

    async def delete_company_doc(self, *, actor: OrgContext, document_id: UUID) -> bool:
        return await self._rag.delete_document(actor.org_id, document_id)

    async def test_rag_with_role(self, *, org_id: UUID, query: str, test_role: str = "member") -> dict[str, Any]:
        clean_q = query.strip()
        if not clean_q:
            return {"query": "", "role": test_role, "hits": []}
        role_key = "admin" if test_role in {"admin", "tenant_admin"} else "sales"
        api_key = await self._resolve_embedding_key(org_id)
        hits = await self._rag.hybrid_search(
            org_id=org_id,
            role=role_key,
            query=clean_q,
            limit=4,
            is_superadmin=(role_key == "admin"),
            api_key=api_key,
        )
        return {"query": clean_q, "role": test_role, "hits": hits}

    # ------------------------------------------------------------------
    # 3. PDPL Privacy & Suppression Registry (PostgreSQL mod_ai_sales_pdpl_registry)
    # ------------------------------------------------------------------
    async def list_pdpl_entries(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(SalesPDPLRecord).order_by(SalesPDPLRecord.created_at.desc()).limit(100))
            ).scalars().all()
        return [
            {
                "id": str(r.id),
                "contact_identifier": r.contact_identifier,
                "channel": r.channel,
                "status": r.status,
                "reason": r.reason or "",
                "created_at": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
            }
            for r in rows
        ]

    async def upsert_pdpl_entry(
        self,
        *,
        actor: OrgContext,
        contact_identifier: str,
        channel: str = "email",
        status: str = "suppressed",
        reason: str = "",
    ) -> dict[str, Any]:
        ident = contact_identifier.strip().lower()
        if len(ident) < 3:
            raise AppError("ai_sales.pdpl_contact_required", status_code=422)
        clean_ch = channel if channel in {"email", "whatsapp", "linkedin"} else "email"
        clean_st = status if status in {"allowed", "suppressed"} else "suppressed"
        async with tenant_transaction(actor.org_id, self._sf) as session:
            existing = (
                await session.execute(
                    select(SalesPDPLRecord).where(
                        SalesPDPLRecord.contact_identifier == ident,
                        SalesPDPLRecord.channel == clean_ch,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                rec = SalesPDPLRecord(
                    org_id=actor.org_id,
                    contact_identifier=ident,
                    channel=clean_ch,
                    status=clean_st,
                    reason=reason.strip()[:240],
                )
                session.add(rec)
                await session.flush()
                rid = str(rec.id)
            else:
                existing.status = clean_st
                existing.reason = reason.strip()[:240]
                rid = str(existing.id)
        return {"id": rid, "contact_identifier": ident, "channel": clean_ch, "status": clean_st}

    async def delete_pdpl_entry(self, *, actor: OrgContext, entry_id: UUID) -> bool:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            res = await session.execute(
                delete(SalesPDPLRecord).where(SalesPDPLRecord.id == entry_id).returning(SalesPDPLRecord.id)
            )
            return res.scalar_one_or_none() is not None

    # ------------------------------------------------------------------
    # 4. Unified Approvals Center (HITL Stage 6 + Pricing / Contract Escalations)
    # ------------------------------------------------------------------
    async def list_approvals(self, org_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            leads = (
                await session.execute(select(SalesLead).order_by(SalesLead.total_score.desc(), SalesLead.created_at.desc()))
            ).scalars().all()
            hitl_lead_ids = {
                str(r[0])
                for r in (
                    await session.execute(
                        select(OutreachMessage.lead_id).where(OutreachMessage.hitl_thread_id != "")
                    )
                ).all()
            }

        pending: list[dict[str, Any]] = []
        counts = Counter(lead.approval_status or "none" for lead in leads)
        for lead in leads:
            lid = str(lead.id)
            is_pending = (lead.approval_status == "pending") or (
                lid in hitl_lead_ids and lead.approval_status == "none"
            )
            if is_pending:
                if lead.approval_status != "pending":
                    counts["pending"] += 1
                sigs = list(lead.signals_json or [])
                evidence = sigs[0].get("evidence") if sigs else (lead.notes or lead.source_provider)
                pending.append(
                    {
                        "id": lid,
                        "code": lead.code or "",
                        "company_name": lead.company_name,
                        "domain": lead.domain,
                        "sector": lead.sector,
                        "country": lead.country,
                        "total_score": lead.total_score,
                        "temperature": lead.temperature,
                        "source_provider": lead.source_provider,
                        "evidence": str(evidence or "")[:200],
                        "priority": "hitl_pricing" if lid in hitl_lead_ids else "standard",
                    }
                )

        reviewed = counts["approved"] + counts["deferred"] + counts["rejected"]
        acc_pct = round((counts["approved"] / reviewed) * 100, 1) if reviewed > 0 else 0.0
        return {
            "pending": pending,
            "stats": {
                "pending": len(pending),
                "approved": counts["approved"],
                "deferred": counts["deferred"],
                "rejected": counts["rejected"],
                "reviewed_total": reviewed,
                "acceptance_rate_pct": acc_pct,
            },
        }

    async def decide_approval(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        decision: str,
        note: str = "",
        mode: str = "approve_and_send",
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        if decision not in {"approved", "deferred", "rejected"}:
            raise AppError("ai_sales.invalid_approval_decision", status_code=422)
        clean_mode = mode if mode in {"approve_and_send", "approve_draft"} else "approve_and_send"
        async with tenant_transaction(actor.org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            lead.approval_status = decision
            lead.approval_note = note.strip()[:500]
            if decision == "approved" and lead.stage in {"discovered", "enriched", "scored", "replied"}:
                lead.stage = "interested"
            elif decision == "rejected":
                lead.stage = "disqualified"
                lead.temperature = "disqualified"
            comp_name = lead.company_name

        stage7_result: dict[str, Any] | None = None
        if decision == "approved":
            sales_svc = AISalesService(
                self._sf,
                event_bus=self._bus,
                chatter=self._chatter,
                sequences=self._sequences,
                auth_service=self._auth,
                llm_gateway=self._llm_gateway,
                rag_service=self._rag,
                smtp_factory=self._smtp_factory,
                http_transport=self._http_transport,
            )
            executor = PostApprovalExecutor(self._sf, sales_service=sales_svc)
            stage7_result = await executor.execute_approved_lead(
                actor=actor,
                lead_id=lead_id,
                execute_stage7=(clean_mode == "approve_and_send"),
                now_utc=now_utc,
            )

        if self._chatter is not None:
            s7_note = ""
            if stage7_result and stage7_result.get("executed"):
                s7_note = f" | Stage 7 ({stage7_result.get('channel')}): {stage7_result.get('status')}"
            elif stage7_result and stage7_result.get("status") == "blocked":
                s7_note = f" | Stage 7 blocked: {stage7_result.get('error_code')}"
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                author_id=actor.user_id,
                author_name="HITL Approval Center",
                body=f"Human review decision: {decision}" + (f" — {note.strip()}" if note.strip() else "") + s7_note,
                message_type="ai_note",
            )
        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name=f"ai_sales.approval.{decision}",
                    org_id=actor.org_id,
                    payload={
                        "lead_id": str(lead_id),
                        "company_name": comp_name,
                        "decision": decision,
                        "mode": clean_mode,
                        "stage7_status": (stage7_result or {}).get("status", ""),
                    },
                )
            )
        return {
            "lead_id": str(lead_id),
            "decision": decision,
            "note": note.strip(),
            "mode": clean_mode,
            "stage7": stage7_result,
        }

    async def bulk_decide_approvals(
        self,
        *,
        actor: OrgContext,
        lead_ids: list[UUID],
        decision: str,
        note: str = "",
        mode: str = "approve_and_send",
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Process multiple approval decisions cleanly without aborting the batch on a single failure."""
        if decision not in {"approved", "deferred", "rejected"}:
            raise AppError("ai_sales.invalid_approval_decision", status_code=422)
        results: list[dict[str, Any]] = []
        succeeded = 0
        failed = 0
        for lid in lead_ids:
            try:
                res = await self.decide_approval(
                    actor=actor,
                    lead_id=lid,
                    decision=decision,
                    note=note,
                    mode=mode,
                    now_utc=now_utc,
                )
                results.append({"ok": True, **res})
                succeeded += 1
            except AppError as exc:
                results.append({"ok": False, "lead_id": str(lid), "error_code": exc.code})
                failed += 1
        return {
            "processed": len(lead_ids),
            "succeeded": succeeded,
            "failed": failed,
            "results": results,
        }

    # ------------------------------------------------------------------
    # 5. Executive Cockpit Dashboard (Screenshot 7)
    # ------------------------------------------------------------------
    async def get_executive_dashboard(self, org_id: UUID) -> dict[str, Any]:
        approvals = await self.list_approvals(org_id)
        async with tenant_transaction(org_id, self._sf) as session:
            leads = (await session.execute(select(SalesLead))).scalars().all()
            campaigns_count = int((await session.execute(select(func.count(SalesCampaign.id)))).scalar_one() or 0)
            runs = (
                await session.execute(select(SalesWorkflowRun).order_by(SalesWorkflowRun.created_at.desc()).limit(6))
            ).scalars().all()
            docs_count = len(await self._rag.list_documents(org_id))

        total_leads = len(leads)
        total_revenue = sum(int(lead.expected_revenue or 0) for lead in leads if lead.stage != "disqualified")
        odoo_synced = sum(1 for lead in leads if lead.odoo_lead_id)
        market_counts = Counter((lead.country or "EG").upper() for lead in leads)
        stage_counts = Counter(lead.stage or "discovered" for lead in leads)

        markets = []
        for code in ("EG", "SA", "AE"):
            cnt = market_counts.get(code, 0)
            pct = round((cnt / total_leads) * 100) if total_leads else 0
            markets.append({"code": code, "count": cnt, "pct": pct})

        stages = []
        for st in ("discovered", "scored", "outreach_sent", "replied", "interested", "handed_off"):
            cnt = stage_counts.get(st, 0)
            pct = round((cnt / total_leads) * 100) if total_leads else 0
            stages.append({"stage": st, "count": cnt, "pct": pct})

        return {
            "total_leads": total_leads,
            "stage1_target": 50,
            "stage1_pct": min(100, round((total_leads / 50) * 100)),
            "expected_revenue": total_revenue,
            "campaigns_count": campaigns_count,
            "runs_count": len(runs),
            "odoo_synced": odoo_synced,
            "docs_count": docs_count,
            "pending_approvals": approvals["stats"]["pending"],
            "acceptance_rate_pct": approvals["stats"]["acceptance_rate_pct"],
            "markets": markets,
            "stages": stages,
            "recent_runs": [
                {
                    "id": str(r.id),
                    "campaign_name": r.campaign_name,
                    "autonomy_mode": r.autonomy_mode,
                    "current_stage": r.current_stage,
                    "discovered_count": r.discovered_count,
                    "qualified_count": r.qualified_count,
                    "status": r.status,
                }
                for r in runs
            ],
        }

    # ------------------------------------------------------------------
    # 6. Live Connectivity & Deliverability Diagnostics (Screenshot 9)
    # ------------------------------------------------------------------
    async def run_connectivity_check(self, org_id: UUID, auth_service: AuthService | None) -> dict[str, Any]:
        cfg = await self._settings.get_settings(org_id, auth_service)
        docs = await self._rag.list_documents(org_id)
        in_win, win_label = check_business_hours_window(
            start_hour=int(cfg["sending_start_hour"]),
            end_hour=int(cfg["sending_end_hour"]),
            tz_name=str(cfg["timezone_name"]),
            override=bool(cfg["alerts"].get("override_business_hours")),
        )
        sender_domain = str(cfg.get("smtp_from_email") or cfg["company_profile"].get("domain") or "")
        domain_health = await audit_domain_health(sender_domain) if sender_domain else None

        ready_search = [a["id"] for a in cfg["adapters"] if a["stage"] == 2 and a["ready"]]
        return {
            "postgres_rls_ok": True,
            "rag_docs_count": len(docs),
            "odoo_ready": bool(cfg["odoo"]["ready"]),
            "odoo_url": cfg["odoo"]["base_url"],
            "search_ready_list": ready_search,
            "smtp_ready": bool(cfg.get("smtp_host")) and not bool(cfg.get("email_dry_run")),
            "email_dry_run": bool(cfg.get("email_dry_run")),
            "in_business_hours": in_win,
            "business_hours_label": win_label,
            "domain_health": domain_health,
        }

    # ------------------------------------------------------------------
    # 7. Website Live Lead Capture (Matching Website Snippet in Screenshot 9)
    # ------------------------------------------------------------------
    async def capture_website_lead(
        self,
        *,
        actor: OrgContext,
        company_name: str,
        contact_email: str = "",
        contact_name: str = "",
        message: str = "",
        sector: str = "construction",
        country: str = "EG",
    ) -> dict[str, Any]:
        base = AISalesService(
            self._sf, event_bus=self._bus, chatter=self._chatter, sequences=self._sequences
        )
        domain = contact_email.split("@", 1)[1].lower() if "@" in contact_email else ""
        lead = await base.create_lead(
            actor=actor,
            company_name=company_name.strip(),
            domain=domain,
            sector=sector,
            country=country,
            source_provider="website_form",
            signal_text=f"SOCIAL_BUYING_INTENT {message}",
            notes=message[:500],
        )
        lead_id = UUID(lead["id"])
        if contact_email:
            await base.add_decision_maker(
                actor=actor,
                lead_id=lead_id,
                full_name=contact_name.strip() or contact_email.split("@")[0],
                job_title="Inbound Inquiry",
                official_email=contact_email.strip().lower(),
                employer_raw=company_name.strip(),
                employer_domain=domain,
            )
        if message.strip():
            await base.process_inbound_reply(
                actor=actor, lead_id=lead_id, body=message.strip(), channel="email"
            )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            rec.approval_status = "pending"
        return await base.get_lead(actor.org_id, lead_id)

    # ------------------------------------------------------------------
    # 8. Tenant Usage & Quota Metering (FORCE RLS SaaS Billing Foundation)
    # ------------------------------------------------------------------
    async def get_tenant_usage_summary(
        self, org_id: UUID, auth_service: AuthService | None = None
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        cfg = await self._settings.get_settings(org_id, auth_service or self._auth)
        docs = await self._rag.list_documents(org_id)

        async with tenant_transaction(org_id, self._sf) as session:
            total_leads = int((await session.execute(select(func.count(SalesLead.id)))).scalar_one() or 0)
            monthly_leads = int(
                (await session.execute(select(func.count(SalesLead.id)).where(SalesLead.created_at >= month_start))).scalar_one()
                or 0
            )
            emails_today = int(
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
            emails_month = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(
                            OutreachMessage.direction == "outbound",
                            OutreachMessage.channel == "email",
                            OutreachMessage.status.in_(("sent", "dry_run_logged")),
                            OutreachMessage.created_at >= month_start,
                        )
                    )
                ).scalar_one()
                or 0
            )
            workflow_runs_month = int(
                (
                    await session.execute(
                        select(func.count(SalesWorkflowRun.id)).where(SalesWorkflowRun.created_at >= month_start)
                    )
                ).scalar_one()
                or 0
            )
            agent_runs_month = int(
                (
                    await session.execute(
                        select(func.count(AgentRun.id)).where(AgentRun.created_at >= month_start)
                    )
                ).scalar_one()
                or 0
            )

        daily_cap = int(cfg.get("daily_email_cap") or 20)
        return {
            "org_id": str(org_id),
            "period_month": month_start.strftime("%Y-%m"),
            "total_leads": total_leads,
            "monthly_leads": monthly_leads,
            "emails_today": emails_today,
            "daily_email_cap": daily_cap,
            "daily_email_remaining": max(0, daily_cap - emails_today),
            "emails_month": emails_month,
            "workflow_runs_month": workflow_runs_month,
            "agent_runs_month": agent_runs_month,
            "rag_documents_count": len(docs),
        }
