"""Post-Approval Stage 7/8 commercial execution engine and SalesWorkflowRun telemetry updater."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.db import tenant_transaction
from modules.ai_sales.models import SalesCampaign, SalesLead, SalesSequence, SalesWorkflowRun
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import DEFAULT_WORKFLOW_CONFIG

logger = structlog.get_logger(__name__)


class PostApprovalExecutor:
    """Bridges Stage 6 HITL Approval -> Stage 7 Outreach & Sequence -> Stage 8 CRM Handover telemetry."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        sales_service: AISalesService,
    ) -> None:
        self._sf = session_factory
        self._sales = sales_service

    async def _load_campaign_wf_config(self, org_id: UUID, campaign_id: UUID | None) -> dict[str, Any]:
        if campaign_id is None:
            return dict(DEFAULT_WORKFLOW_CONFIG)
        async with tenant_transaction(org_id, self._sf) as session:
            camp = (
                await session.execute(select(SalesCampaign).where(SalesCampaign.id == campaign_id))
            ).scalar_one_or_none()
            if camp is None:
                return dict(DEFAULT_WORKFLOW_CONFIG)
            return {**DEFAULT_WORKFLOW_CONFIG, **dict(camp.workflow_config_json or {})}

    async def _enroll_in_active_sequence(
        self,
        *,
        org_id: UUID,
        campaign_id: UUID | None,
        channel: str,
    ) -> bool:
        async with tenant_transaction(org_id, self._sf) as session:
            stmt = select(SalesSequence).where(
                SalesSequence.is_active.is_(True),
                SalesSequence.channel == channel,
            )
            if campaign_id is not None:
                camp_seq = (
                    await session.execute(stmt.where(SalesSequence.campaign_id == campaign_id).limit(1))
                ).scalar_one_or_none()
                seq = camp_seq or (await session.execute(stmt.limit(1))).scalar_one_or_none()
            else:
                seq = (await session.execute(stmt.limit(1))).scalar_one_or_none()
            if seq is None:
                return False
            seq.enrolled_count = int(seq.enrolled_count or 0) + 1
            seq.active_count = int(seq.active_count or 0) + 1
            await session.flush()
            return True

    async def _update_latest_run_after_stage7(
        self,
        *,
        org_id: UUID,
        campaign_id: UUID | None,
        channel: str,
        llm_tokens: int,
        estimated_cost_usd: float,
    ) -> bool:
        if campaign_id is None:
            return False
        async with tenant_transaction(org_id, self._sf) as session:
            run = (
                await session.execute(
                    select(SalesWorkflowRun)
                    .where(SalesWorkflowRun.campaign_id == campaign_id)
                    .order_by(SalesWorkflowRun.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if run is None:
                return False

            remaining_pending = int(
                (
                    await session.execute(
                        select(func.count(SalesLead.id)).where(
                            SalesLead.campaign_id == campaign_id,
                            SalesLead.approval_status == "pending",
                        )
                    )
                ).scalar_one()
                or 0
            )
            run.sent_count = int(run.sent_count or 0) + 1
            run.llm_tokens_used = int(run.llm_tokens_used or 0) + max(0, int(llm_tokens))
            run.estimated_cost_usd = Decimal(str(run.estimated_cost_usd or 0)) + Decimal(
                f"{max(0.0, float(estimated_cost_usd)):.6f}"
            )
            steps = [dict(s) for s in (run.steps_json or [])]
            for st in steps:
                snum = int(st.get("stage_number") or 0)
                if snum == 6:
                    st["items_out"] = int(st.get("items_out") or 0) + 1
                    st["status"] = "completed" if remaining_pending == 0 else "waiting_human"
                elif snum == 7:
                    st["items_out"] = int(st.get("items_out") or 0) + 1
                    st["status"] = "completed"
                    tools = list(st.get("tools_used") or [])
                    if channel not in tools:
                        tools.append(channel)
                    st["tools_used"] = tools
            run.steps_json = steps
            if remaining_pending == 0:
                run.status = "completed"
                run.current_stage = max(int(run.current_stage or 6), 7)
            await session.flush()
            return True

    async def record_run_handoff(self, *, org_id: UUID, campaign_id: UUID | None, crm_tool: str = "handoff") -> bool:
        """Update Stage 8 telemetry on the campaign's latest workflow run when a lead is handed off."""
        if campaign_id is None:
            return False
        async with tenant_transaction(org_id, self._sf) as session:
            run = (
                await session.execute(
                    select(SalesWorkflowRun)
                    .where(SalesWorkflowRun.campaign_id == campaign_id)
                    .order_by(SalesWorkflowRun.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if run is None:
                return False
            run.handed_off_count = int(run.handed_off_count or 0) + 1
            steps = [dict(s) for s in (run.steps_json or [])]
            for st in steps:
                if int(st.get("stage_number") or 0) == 8:
                    st["items_in"] = max(int(st.get("items_in") or 0), run.handed_off_count)
                    st["items_out"] = run.handed_off_count
                    st["status"] = "completed"
                    tools = list(st.get("tools_used") or [])
                    if crm_tool not in tools:
                        tools.append(crm_tool)
                    st["tools_used"] = tools
            run.steps_json = steps
            run.current_stage = 8
            await session.flush()
            return True

    async def execute_approved_lead(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        execute_stage7: bool = True,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Run Stage 7 outreach + sequence enrollment after a human approves a lead (Option A)."""
        if not execute_stage7:
            return {
                "executed": False,
                "status": "approved_draft_only",
                "channel": "",
                "outreach_id": "",
                "sequence_enrolled": False,
                "run_updated": False,
            }

        lead = await self._sales.get_lead(actor.org_id, lead_id)
        campaign_uuid = UUID(str(lead["campaign_id"])) if lead.get("campaign_id") else None
        wf_cfg = await self._load_campaign_wf_config(actor.org_id, campaign_uuid)
        channel = str(wf_cfg.get("outreach_channel") or "email").strip().lower()
        if channel not in {"email", "linkedin", "whatsapp"}:
            channel = "email"
        dry_run_override = bool(wf_cfg.get("outreach_dry_run", True)) if campaign_uuid is not None else None

        try:
            msg = await self._sales.send_outreach(
                actor=actor,
                lead_id=lead_id,
                channel=channel,
                now_utc=now_utc,
                step_number=1,
                dry_run_override=dry_run_override,
            )
        except AppError as exc:
            logger.warning(
                "post_approval_stage7_blocked",
                lead_id=str(lead_id),
                channel=channel,
                code=exc.code,
            )
            return {
                "executed": False,
                "status": "blocked",
                "error_code": exc.code,
                "channel": channel,
                "outreach_id": "",
                "sequence_enrolled": False,
                "run_updated": False,
            }

        seq_enrolled = False
        if bool(wf_cfg.get("auto_enroll_sequence", True)):
            seq_enrolled = await self._enroll_in_active_sequence(
                org_id=actor.org_id,
                campaign_id=campaign_uuid,
                channel=channel,
            )

        run_updated = await self._update_latest_run_after_stage7(
            org_id=actor.org_id,
            campaign_id=campaign_uuid,
            channel=channel,
            llm_tokens=int(msg.get("llm_tokens_used") or 0),
            estimated_cost_usd=float(msg.get("estimated_cost_usd") or 0.0),
        )
        return {
            "executed": True,
            "status": str(msg.get("status") or "dry_run_logged"),
            "channel": channel,
            "outreach_id": str(msg.get("id") or ""),
            "provider_message_id": str(msg.get("provider_message_id") or ""),
            "sequence_enrolled": seq_enrolled,
            "run_updated": run_updated,
        }


__all__ = ["PostApprovalExecutor"]
