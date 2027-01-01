"""Sequence drip worker (Day 0/3/7) & campaign scheduler bridge for `modules/ai_sales`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.automation import SchedulerService
from framework.kernel.errors import AppError
from framework.runtime.automation_models import ScheduledJob
from framework.runtime.db import tenant_transaction
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesLead,
    SalesPDPLRecord,
    SalesSequence,
)
from modules.ai_sales.providers import DEFAULT_SEQUENCE_STEPS
from modules.ai_sales.service import AISalesService
from modules.ai_sales.worker_alerts import _system_actor

logger = structlog.get_logger(__name__)

_SCHEDULE_INTERVAL_SECONDS: dict[str, int] = {
    "daily": 86_400,
    "weekly": 604_800,
}


class AISalesSequenceDripWorker:
    """Executes due multi-step follow-up touches (Day 0/3/7) with strict reply & PDPL auto-stop."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        sales_service: AISalesService,
    ) -> None:
        self._sf = session_factory
        self._sales = sales_service

    async def _is_pdpl_suppressed(self, org_id: UUID, lead_id: UUID) -> bool:
        async with tenant_transaction(org_id, self._sf) as session:
            dms = (
                await session.execute(select(LeadDecisionMaker.official_email).where(LeadDecisionMaker.lead_id == lead_id))
            ).scalars().all()
            emails = [e.strip().lower() for e in dms if e and "@" in e]
            if not emails:
                return False
            hit = (
                await session.execute(
                    select(SalesPDPLRecord.id).where(
                        func.lower(SalesPDPLRecord.contact_identifier).in_(emails),
                        SalesPDPLRecord.status == "suppressed",
                    ).limit(1)
                )
            ).scalar_one_or_none()
            return hit is not None

    async def _evaluate_lead_step(
        self,
        *,
        org_id: UUID,
        lead_id: UUID,
        channel: str,
        steps: list[dict[str, Any]],
        stop_on_reply: bool,
        stop_on_pdpl: bool,
        now: datetime,
    ) -> tuple[str, dict[str, Any] | None, int]:
        if stop_on_pdpl and await self._is_pdpl_suppressed(org_id, lead_id):
            return "stopped_pdpl", None, 0

        async with tenant_transaction(org_id, self._sf) as session:
            msgs = (
                await session.execute(
                    select(OutreachMessage)
                    .where(OutreachMessage.lead_id == lead_id, OutreachMessage.channel == channel)
                    .order_by(OutreachMessage.created_at.asc())
                )
            ).scalars().all()

        if stop_on_reply and any(
            m.direction == "inbound" and m.status in {"replied", "suppressed", "bounced"} for m in msgs
        ):
            return "stopped_reply", None, 0

        outbound = [m for m in msgs if m.direction == "outbound" and m.status in {"sent", "dry_run_logged"}]
        next_idx = len(outbound)
        if next_idx >= len(steps):
            return "finished", None, 0

        step_def = steps[next_idx]
        required_days = int(step_def.get("delay_days") or step_def.get("day") or 0)
        if next_idx > 0 and outbound:
            first_sent_at = outbound[0].created_at
            if first_sent_at is not None:
                if first_sent_at.tzinfo is None:
                    first_sent_at = first_sent_at.replace(tzinfo=UTC)
                if now < first_sent_at + timedelta(days=required_days):
                    return "not_due_yet", None, 0
        step_num = int(step_def.get("step_number") or (next_idx + 1))
        return "due", step_def, step_num

    async def run_org_drip(
        self,
        *,
        org_id: UUID,
        actor_id: UUID | None = None,
        now_utc: datetime | None = None,
        max_sends: int = 20,
    ) -> dict[str, Any]:
        now = now_utc or datetime.now(UTC)
        actor = _system_actor(org_id, actor_id)
        async with tenant_transaction(org_id, self._sf) as session:
            sequences = (
                await session.execute(select(SalesSequence).where(SalesSequence.is_active.is_(True)))
            ).scalars().all()
            seq_specs = [
                (
                    s.id,
                    s.campaign_id,
                    s.channel,
                    list(s.steps_json or list(DEFAULT_SEQUENCE_STEPS)),
                    bool(s.stop_on_reply),
                    bool(s.stop_on_pdpl),
                )
                for s in sequences
            ]

        sent_count = 0
        stopped_reply = 0
        stopped_pdpl = 0
        not_due = 0
        cap_reached = False

        for seq_id, campaign_id, channel, steps, stop_on_reply, stop_on_pdpl in seq_specs:
            if sent_count >= max_sends or cap_reached:
                break
            async with tenant_transaction(org_id, self._sf) as session:
                stmt = select(SalesLead.id).where(
                    SalesLead.suppressed.is_(False),
                    SalesLead.total_score >= 40,
                    SalesLead.stage.in_(("scored", "outreach_sent")),
                )
                if campaign_id is not None:
                    stmt = stmt.where(SalesLead.campaign_id == campaign_id)
                lead_ids = list((await session.execute(stmt.limit(50))).scalars().all())

            seq_replied = 0
            for lead_id in lead_ids:
                if sent_count >= max_sends:
                    break
                verdict, step_def, step_num = await self._evaluate_lead_step(
                    org_id=org_id,
                    lead_id=lead_id,
                    channel=channel,
                    steps=steps,
                    stop_on_reply=stop_on_reply,
                    stop_on_pdpl=stop_on_pdpl,
                    now=now,
                )
                if verdict == "stopped_reply":
                    stopped_reply += 1
                    seq_replied += 1
                    continue
                if verdict == "stopped_pdpl":
                    stopped_pdpl += 1
                    continue
                if verdict != "due" or step_def is None:
                    not_due += 1
                    continue

                try:
                    await self._sales.send_outreach(
                        actor=actor,
                        lead_id=lead_id,
                        channel=channel,
                        now_utc=now,
                        step_number=step_num,
                        step_angle=str(step_def.get("angle") or ""),
                    )
                    sent_count += 1
                except AppError as exc:
                    if exc.code in {"ai_sales.daily_email_cap_reached", "ai_sales.outside_business_hours"}:
                        cap_reached = True
                        break
                    logger.warning("sequence_drip_lead_skipped", lead_id=str(lead_id), code=exc.code)

            if seq_replied > 0:
                async with tenant_transaction(org_id, self._sf) as session:
                    seq_row = (
                        await session.execute(select(SalesSequence).where(SalesSequence.id == seq_id))
                    ).scalar_one_or_none()
                    if seq_row is not None:
                        seq_row.replied_count = max(int(seq_row.replied_count or 0), seq_replied)

        return {
            "status": "completed",
            "dispatched": sent_count,
            "stopped_on_reply": stopped_reply,
            "stopped_on_pdpl": stopped_pdpl,
            "not_due_yet": not_due,
            "cap_or_window_paused": cap_reached,
        }


class AISalesCampaignSchedulerBridge:
    """Bridges `SalesCampaign.schedule_interval` and default AI Sales workers into `core_scheduled_jobs`."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        scheduler: SchedulerService,
    ) -> None:
        self._sf = session_factory
        self._scheduler = scheduler

    async def sync_campaign_schedule(
        self,
        *,
        org_id: UUID,
        campaign_id: UUID,
        campaign_name: str,
        schedule_interval: str,
    ) -> dict[str, Any] | None:
        job_name = f"ai_sales:campaign:{campaign_id}"
        interval_sec = _SCHEDULE_INTERVAL_SECONDS.get(schedule_interval.strip().lower())

        async with tenant_transaction(org_id, self._sf) as session:
            existing = (
                await session.execute(select(ScheduledJob).where(ScheduledJob.name == job_name).limit(1))
            ).scalar_one_or_none()
            if existing is not None:
                if interval_sec is None:
                    existing.is_active = False
                else:
                    existing.is_active = True
                    existing.interval_seconds = interval_sec
                    existing.description = f"Scheduled AI Sales campaign: {campaign_name}"
                await session.flush()
                return {"id": str(existing.id), "name": existing.name, "is_active": existing.is_active}

        if interval_sec is None:
            return None
        return await self._scheduler.create_job(
            org_id=org_id,
            name=job_name,
            description=f"Scheduled AI Sales campaign: {campaign_name}",
            schedule_type="interval",
            interval_seconds=interval_sec,
            action_type="ai_sales.run_campaign",
            action_config={"campaign_id": str(campaign_id)},
            is_active=True,
        )

    async def provision_default_workers(self, org_id: UUID) -> list[dict[str, Any]]:
        """Idempotently create tenant-scoped IMAP Poller & Sequence Drip jobs in `core_scheduled_jobs`."""
        specs = [
            ("ai_sales:imap_poller", "AI Sales IMAP Reply & Bounce Poller", 300, "ai_sales.imap_poll"),
            ("ai_sales:sequence_drip", "AI Sales Sequence Drip (Day 0/3/7)", 900, "ai_sales.sequence_drip"),
        ]
        created: list[dict[str, Any]] = []
        async with tenant_transaction(org_id, self._sf) as session:
            existing_names = set(
                (
                    await session.execute(
                        select(ScheduledJob.name).where(ScheduledJob.name.in_([s[0] for s in specs]))
                    )
                ).scalars().all()
            )
        for name, desc, interval, action_type in specs:
            if name not in existing_names:
                job = await self._scheduler.create_job(
                    org_id=org_id,
                    name=name,
                    description=desc,
                    schedule_type="interval",
                    interval_seconds=interval,
                    action_type=action_type,
                    action_config={},
                    is_active=True,
                )
                created.append(job)
        return created
