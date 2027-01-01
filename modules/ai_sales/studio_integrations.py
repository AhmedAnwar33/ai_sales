"""Sequences, Unified Inbox, Odoo 19 Bidirectional Sync, HubSpot Push & Rescore mixin."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService
from modules.ai_sales.adapters import HubSpotCRMAdapter
from modules.ai_sales.engine import detect_buying_signals, score_lead
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesLead,
    SalesSequence,
)
from modules.ai_sales.providers import DEFAULT_SEQUENCE_STEPS
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.odoo_connector.client import OdooConnectionConfig, OdooConnectorClient


class AISalesStudioIntegrationsMixin:
    """Mixin handling sequences, unified inbox, Odoo 19 / HubSpot sync & AI lead rescoring."""

    _sf: async_sessionmaker[AsyncSession]
    _bus: EventBus | None
    _chatter: ChatterService | None
    _base: AISalesService

    if TYPE_CHECKING:
        async def _resolve_odoo_config(
            self, org_id: UUID, auth_service: AuthService | None
        ) -> OdooConnectionConfig | None: ...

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

    async def sync_leads_from_odoo(
        self,
        *,
        actor: OrgContext,
        auth_service: AuthService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        xmlrpc_executor: Any | None = None,
    ) -> dict[str, Any]:
        """Bidirectional Odoo 19 sync: reads stage/probability/revenue updates back into `SalesLead`."""
        cfg = await self._resolve_odoo_config(actor.org_id, auth_service)
        if cfg is None:
            return {"status": "not_configured", "synced_count": 0, "updated": []}

        async with tenant_transaction(actor.org_id, self._sf) as session:
            rows = (
                await session.execute(select(SalesLead).where(SalesLead.odoo_lead_id != ""))
            ).scalars().all()
            id_map: dict[int, UUID] = {}
            for r in rows:
                raw_ext = str(r.odoo_lead_id or "").strip()
                if raw_ext.isdigit():
                    id_map[int(raw_ext)] = r.id

        if not id_map:
            return {"status": "noop", "synced_count": 0, "updated": []}

        client = OdooConnectorClient(cfg, transport=transport, xmlrpc_executor=xmlrpc_executor)
        odoo_rows, protocol = await client.read_crm_leads(sorted(id_map.keys()))

        updated: list[dict[str, Any]] = []
        async with tenant_transaction(actor.org_id, self._sf) as session:
            for item in odoo_rows:
                ext_id = int(item.get("id") or 0)
                lead_uuid = id_map.get(ext_id)
                if lead_uuid is None:
                    continue
                rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_uuid))).scalar_one_or_none()
                if rec is None:
                    continue
                prob = float(item.get("probability") or 0.0)
                is_active = bool(item.get("active", True))
                exp_rev = item.get("expected_revenue")
                if exp_rev is not None and float(exp_rev) > 0:
                    rec.expected_revenue = int(float(exp_rev))
                new_stage = rec.stage
                if prob >= 100.0:
                    new_stage = "handed_off"
                    rec.temperature = "hot"
                elif not is_active and prob <= 0.0:
                    new_stage = "disqualified"
                    rec.temperature = "disqualified"
                elif prob >= 50.0 and rec.stage in {"discovered", "enriched", "scored", "outreach_sent"}:
                    new_stage = "interested"
                rec.stage = new_stage
                updated.append(
                    {
                        "lead_id": str(lead_uuid),
                        "odoo_lead_id": str(ext_id),
                        "stage": new_stage,
                        "probability": prob,
                        "expected_revenue": rec.expected_revenue,
                    }
                )

        if self._chatter is not None:
            for upd in updated:
                await self._chatter.post_message(
                    org_id=actor.org_id,
                    model_name="ai_sales.lead",
                    record_id=upd["lead_id"],
                    author_id=actor.user_id,
                    author_name="Odoo 19 Bidirectional Sync",
                    body=f"Synced from Odoo 19 #{upd['odoo_lead_id']} ({protocol}): stage={upd['stage']}, prob={upd['probability']}%, rev={upd['expected_revenue']}",
                    message_type="ai_note",
                )
        return {"status": "completed", "protocol": protocol, "synced_count": len(updated), "updated": updated}

    async def push_lead_to_hubspot(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        auth_service: AuthService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        """Push an enriched B2B opportunity to HubSpot CRM Deals API using Vault token."""
        async with tenant_transaction(actor.org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is None:
                raise AppError("ai_sales.lead_not_found", status_code=404)
            deal_name = f"{lead.company_name} ({lead.code or lead.sector})"
            description = (
                f"AI Score: {lead.total_score}% | Sector: {lead.sector} | Domain: {lead.domain} | "
                f"ERP: {lead.current_erp} | Expected Revenue: {lead.expected_revenue}"
            )

        secrets = await AISalesSettingsService(self._sf).load_provider_secrets(actor.org_id, auth_service)
        adapter = HubSpotCRMAdapter(
            access_token=str(secrets.get("hubspot_access_token") or ""),
            transport=transport,
        )
        res = await adapter.create_deal(deal_name=deal_name, description=description)
        ext_id = str(res.get("external_id") or "")
        mode = str(res.get("mode") or "preview")

        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            tag = f"[HubSpot Deal #{ext_id}]"
            if tag not in (rec.notes or ""):
                rec.notes = f"{(rec.notes or '').strip()}\n{tag}".strip()

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                author_id=actor.user_id,
                author_name="HubSpot CRM Sync",
                body=f"HubSpot deal sync ({mode}) -> #{ext_id}",
                message_type="ai_note",
            )
        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.lead.pushed_to_hubspot",
                    org_id=actor.org_id,
                    payload={"lead_id": str(lead_id), "hubspot_deal_id": ext_id, "mode": mode},
                )
            )
        return {"lead_id": str(lead_id), "hubspot_deal_id": ext_id, "mode": mode}

    async def rescore_lead(self, *, actor: OrgContext, lead_id: UUID) -> dict[str, Any]:
        """Re-run 12-signal detection and 3-Axis AI Scoring on an existing SalesLead."""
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
