"""Production background workers for `modules/ai_sales` built strictly on `SchedulerService` (SKIP LOCKED + FORCE RLS).

Workers:
1. `AISalesAlertDispatcher` — Telegram Bot API + SSRF-safe Generic Webhook alerts.
2. `AISalesImapPollerWorker` — IMAP4_SSL reply/bounce/OOO poller with PDPL auto-suppression & bounce-rate auto-pause.
3. `AISalesSequenceDripWorker` — Day 0 / Day 3 / Day 7 follow-up sender with reply & PDPL auto-stop.
4. `AISalesCampaignSchedulerBridge` — Syncs `SalesCampaign.schedule_interval` into `core_scheduled_jobs` and runs due campaigns.
"""

from __future__ import annotations

import asyncio
import email
import hashlib
import hmac
import imaplib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.header import decode_header
from email.utils import parseaddr
from typing import Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.automation import SchedulerService
from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import EventBus
from framework.runtime.automation_models import ScheduledJob
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction, unscoped_transaction
from framework.runtime.sequences import SequenceService
from framework.security.models import Organization
from framework.security.service import AuthService
from framework.security.ssrf import SSRFBlockedError, safe_fetch
from modules.ai_sales.adapters import detect_bounce_or_ooo
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesLead,
    SalesPDPLRecord,
    SalesSequence,
    SalesTenantSettings,
)
from modules.ai_sales.providers import DEFAULT_SEQUENCE_STEPS
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.ai_sales.studio_service import AISalesStudioService

logger = structlog.get_logger(__name__)

_SYSTEM_ACTOR_UUID = UUID("00000000-0000-0000-0000-000000000000")
_SCHEDULE_INTERVAL_SECONDS: dict[str, int] = {
    "daily": 86_400,
    "weekly": 604_800,
}


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts = decode_header(raw)
    decoded: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded).strip()


def _extract_email_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or ""):
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    return payload.decode(part.get_content_charset() or "utf-8", errors="replace").strip()
        return ""
    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload.decode(msg.get_content_charset() or "utf-8", errors="replace").strip()
    return str(msg.get_payload() or "").strip()


def _system_actor(org_id: UUID, actor_id: UUID | None = None) -> OrgContext:
    return OrgContext(
        org_id=org_id,
        user_id=actor_id or _SYSTEM_ACTOR_UUID,
        role="tenant_admin",
        is_superadmin=False,
    )


# =============================================================================
# 1. Alerts Dispatcher (Telegram Bot API + SSRF-Guarded Generic Webhook)
# =============================================================================


class AISalesAlertDispatcher:
    """Dispatches tenant-configured alerts to Telegram Bot API and/or SSRF-safe Generic Webhook."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        auth_service: AuthService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._sf = session_factory
        self._auth = auth_service
        self._transport = transport

    async def send_alert(
        self,
        *,
        org_id: UUID,
        event_kind: str,
        title: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        settings_svc = AISalesSettingsService(self._sf)
        cfg = await settings_svc.get_settings(org_id, self._auth)
        secrets = await settings_svc.load_provider_secrets(org_id, self._auth)
        alerts = dict(cfg.get("alerts") or {})

        flag_map = {
            "hot_reply": ("on_hot_reply", "alert_on_hot_reply"),
            "hitl_pending": ("on_hitl_pending", "alert_on_stage6_hitl"),
            "high_bounce": ("on_high_bounce", "alert_on_bounce_pause"),
        }
        flag_keys = flag_map.get(event_kind)
        if flag_keys and not any(alerts.get(k, True) for k in flag_keys):
            return {"status": "suppressed_by_policy", "event_kind": event_kind}

        res: dict[str, Any] = {"event_kind": event_kind, "telegram": "skipped", "webhook": "skipped"}
        tg_token = str(secrets.get("telegram_bot_token") or "").strip()
        tg_chat = str(alerts.get("telegram_chat_id") or "").strip()
        if tg_token and tg_chat:
            res["telegram"] = await self._send_telegram(tg_token, tg_chat, f"🔔 {title}\n{message}")

        webhook_url = str(alerts.get("webhook_url") or alerts.get("generic_webhook_url") or "").strip()
        if webhook_url:
            res["webhook"] = await self._send_webhook(
                webhook_url,
                {"event": event_kind, "org_id": str(org_id), "title": title, "message": message, "metadata": metadata or {}},
            )
        return res

    async def _send_telegram(self, token: str, chat_id: str, text: str) -> str:
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=8.0) as client:
                resp = await client.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": chat_id, "text": text[:4000]},
                )
                return "sent" if resp.status_code < 400 else f"http_{resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            logger.warning("ai_sales_telegram_alert_failed", error=str(exc))
            return f"error:{type(exc).__name__}"

    async def _send_webhook(self, url: str, payload: dict[str, Any]) -> str:
        try:
            resp = await safe_fetch(
                url,
                method="POST",
                json=payload,
                timeout=8.0,
                transport=self._transport,
            )
            return "sent" if resp.status_code < 400 else f"http_{resp.status_code}"
        except SSRFBlockedError as exc:
            logger.warning("ai_sales_webhook_ssrf_blocked", reason=exc.reason)
            return "ssrf_blocked"
        except Exception as exc:  # noqa: BLE001
            logger.warning("ai_sales_webhook_alert_failed", error=str(exc))
            return f"error:{type(exc).__name__}"


# =============================================================================
# 2. IMAP Poller Worker (Replies, Hard-Bounce PDPL Suppression, Auto-Pause)
# =============================================================================


class AISalesImapPollerWorker:
    """Polls tenant IMAP inbox for UNSEEN replies/bounces strictly inside FORCE RLS."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        sales_service: AISalesService,
        auth_service: AuthService | None = None,
        alert_dispatcher: AISalesAlertDispatcher | None = None,
        imap_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        self._sf = session_factory
        self._sales = sales_service
        self._auth = auth_service
        self._alerts = alert_dispatcher or AISalesAlertDispatcher(session_factory, auth_service=auth_service)
        self._imap_factory = imap_factory or (lambda host, port: imaplib.IMAP4_SSL(host, port))

    def _fetch_unseen_sync(self, host: str, port: int, user: str, password: str, max_messages: int) -> list[bytes]:
        conn = self._imap_factory(host, port)
        try:
            conn.login(user, password)
            conn.select("INBOX")
            status, data = conn.search(None, "UNSEEN")
            if status != "OK" or not data or not data[0]:
                return []
            ids = data[0].split()[:max_messages]
            raw_list: list[bytes] = []
            for mid in ids:
                f_status, msg_data = conn.fetch(mid, "(RFC822)")
                if f_status == "OK" and msg_data:
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                            raw_list.append(item[1])
                            break
            return raw_list
        finally:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass

    async def _find_matching_lead(self, org_id: UUID, sender_email: str, body: str) -> tuple[UUID, str] | None:
        norm = sender_email.strip().lower()
        domain = norm.split("@", 1)[1] if "@" in norm else ""
        async with tenant_transaction(org_id, self._sf) as session:
            if norm:
                dm = (
                    await session.execute(
                        select(LeadDecisionMaker).where(func.lower(LeadDecisionMaker.official_email) == norm).limit(1)
                    )
                ).scalar_one_or_none()
                if dm is not None:
                    return dm.lead_id, norm

            if domain:
                lead = (
                    await session.execute(select(SalesLead).where(func.lower(SalesLead.domain) == domain).limit(1))
                ).scalar_one_or_none()
                if lead is not None:
                    return lead.id, norm or f"contact@{domain}"

            # For mailer-daemon bounces, check if any tenant lead DM email appears in the bounce body
            low_body = body.lower()
            dms = (await session.execute(select(LeadDecisionMaker).limit(200))).scalars().all()
            for dm in dms:
                em = (dm.official_email or "").strip().lower()
                if em and em in low_body:
                    return dm.lead_id, em
        return None

    async def _record_hard_bounce(self, org_id: UUID, lead_id: UUID, contact_email: str, subject: str, body: str) -> None:
        async with tenant_transaction(org_id, self._sf) as session:
            session.add(
                OutreachMessage(
                    org_id=org_id,
                    lead_id=lead_id,
                    direction="inbound",
                    channel="email",
                    subject=subject[:220] or "Hard Bounce",
                    body=body[:2000],
                    status="bounced",
                )
            )
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is not None:
                lead.suppressed = True
                lead.suppression_reason = "hard_bounce"
                lead.stage = "disqualified"
                lead.temperature = "disqualified"
            if contact_email:
                exists = (
                    await session.execute(
                        select(SalesPDPLRecord).where(
                            SalesPDPLRecord.contact_identifier == contact_email,
                            SalesPDPLRecord.channel == "email",
                        )
                    )
                ).scalar_one_or_none()
                if exists is None:
                    session.add(
                        SalesPDPLRecord(
                            org_id=org_id,
                            contact_identifier=contact_email,
                            channel="email",
                            status="suppressed",
                            reason="hard_bounce_auto_suppressed",
                        )
                    )

    async def _check_bounce_rate_auto_pause(
        self,
        *,
        org_id: UUID,
        threshold_pct: float,
        min_outbound_sample: int = 3,
    ) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            outbound_cnt = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(
                            OutreachMessage.direction == "outbound",
                            OutreachMessage.channel == "email",
                            OutreachMessage.status.in_(("sent", "dry_run_logged")),
                        )
                    )
                ).scalar_one()
                or 0
            )
            bounce_cnt = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(
                            OutreachMessage.direction == "inbound",
                            OutreachMessage.status == "bounced",
                        )
                    )
                ).scalar_one()
                or 0
            )
            rate = round((bounce_cnt / outbound_cnt) * 100.0, 2) if outbound_cnt > 0 else 0.0
            paused = False
            if outbound_cnt >= min_outbound_sample and rate >= threshold_pct:
                row = (await session.execute(select(SalesTenantSettings).limit(1))).scalar_one_or_none()
                if row is None:
                    row = SalesTenantSettings(org_id=org_id, email_dry_run=True)
                    session.add(row)
                else:
                    row.email_dry_run = True
                paused = True

        if paused:
            await self._alerts.send_alert(
                org_id=org_id,
                event_kind="high_bounce",
                title="AI Sales Auto-Paused (High Bounce Rate)",
                message=f"Bounce rate reached {rate}% ({bounce_cnt}/{outbound_cnt}) >= {threshold_pct}%. Switched email_dry_run=True.",
                metadata={"bounce_rate_pct": rate, "bounces": bounce_cnt, "outbound": outbound_cnt},
            )
        return {"bounce_rate_pct": rate, "auto_paused": paused}

    async def poll_org_inbox(
        self,
        *,
        org_id: UUID,
        actor_id: UUID | None = None,
        max_messages: int = 25,
        min_outbound_sample: int = 3,
    ) -> dict[str, Any]:
        settings_svc = AISalesSettingsService(self._sf)
        cfg = await settings_svc.get_settings(org_id, self._auth)
        secrets = await settings_svc.load_provider_secrets(org_id, self._auth)
        imap_host = str(cfg.get("imap_host") or "").strip()
        imap_port = int(cfg.get("imap_port") or 993)
        imap_user = str(cfg.get("imap_user") or "").strip()
        imap_password = str(secrets.get("imap_password") or "").strip()
        if not (imap_host and imap_user and imap_password):
            return {"status": "not_configured", "processed": 0, "bounces": 0, "ooo": 0, "replies": 0}

        raw_messages = await asyncio.to_thread(
            self._fetch_unseen_sync, imap_host, imap_port, imap_user, imap_password, max_messages
        )
        actor = _system_actor(org_id, actor_id)
        bounces = 0
        ooo = 0
        replies = 0
        unmatched = 0

        for raw in raw_messages:
            parsed = email.message_from_bytes(raw)
            _, sender_addr = parseaddr(str(parsed.get("From") or ""))
            subject = _decode_mime_header(parsed.get("Subject"))
            body = _extract_email_body(parsed)
            match = await self._find_matching_lead(org_id, sender_addr, body)
            if match is None:
                unmatched += 1
                continue
            lead_id, contact_email = match
            bounce_kind = detect_bounce_or_ooo(subject, body, sender_addr)
            if bounce_kind == "hard_bounce":
                await self._record_hard_bounce(org_id, lead_id, contact_email, subject, body)
                bounces += 1
                continue
            if bounce_kind == "out_of_office":
                async with tenant_transaction(org_id, self._sf) as session:
                    session.add(
                        OutreachMessage(
                            org_id=org_id,
                            lead_id=lead_id,
                            direction="inbound",
                            channel="email",
                            subject=subject[:220] or "Out of Office",
                            body=body[:2000],
                            status="ooo",
                        )
                    )
                ooo += 1
                continue

            res = await self._sales.process_inbound_reply(
                actor=actor, lead_id=lead_id, body=body or subject, channel="email"
            )
            replies += 1
            if res["classification"]["intent"] == "positive_interest":
                await self._alerts.send_alert(
                    org_id=org_id,
                    event_kind="hot_reply",
                    title="Hot Lead Reply Received",
                    message=f"Positive reply from {contact_email}: {(body or subject)[:200]}",
                    metadata={"lead_id": str(lead_id)},
                )

        threshold = float((cfg.get("alerts") or {}).get("bounce_rate_pause_pct") or 5.0)
        pause_info = await self._check_bounce_rate_auto_pause(
            org_id=org_id, threshold_pct=threshold, min_outbound_sample=min_outbound_sample
        )
        return {
            "status": "completed",
            "fetched": len(raw_messages),
            "replies": replies,
            "bounces": bounces,
            "ooo": ooo,
            "unmatched": unmatched,
            **pause_info,
        }


# =============================================================================
# 3. Sequence Drip Worker (Day 0 / Day 3 / Day 7 + Reply & PDPL Auto-Stop)
# =============================================================================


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
    ) -> tuple[str, dict[str, Any] | None]:
        if stop_on_pdpl and await self._is_pdpl_suppressed(org_id, lead_id):
            return "stopped_pdpl", None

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
            return "stopped_reply", None

        outbound = [m for m in msgs if m.direction == "outbound" and m.status in {"sent", "dry_run_logged"}]
        next_idx = len(outbound)
        if next_idx >= len(steps):
            return "finished", None

        step_def = steps[next_idx]
        required_days = int(step_def.get("delay_days") or step_def.get("day") or 0)
        if next_idx > 0 and outbound:
            first_sent_at = outbound[0].created_at
            if first_sent_at is not None:
                if first_sent_at.tzinfo is None:
                    first_sent_at = first_sent_at.replace(tzinfo=UTC)
                if now < first_sent_at + timedelta(days=required_days):
                    return "not_due_yet", None
        return "due", step_def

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
                verdict, step_def = await self._evaluate_lead_step(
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


# =============================================================================
# 4. Campaign Scheduler Bridge + Registration on AutomationEngine
# =============================================================================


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


def _build_sales_service_from_app(app: Any) -> AISalesService:
    return AISalesService(
        app.state.session_factory,
        event_bus=app.state.event_bus,
        chatter=getattr(app.state, "chatter_service", None),
        sequences=getattr(app.state, "sequence_service", None),
        agent_runtime=getattr(app.state, "agent_runtime", None),
        auth_service=getattr(app.state, "auth_service", None),
        llm_gateway=getattr(app.state, "llm_gateway", None),
        rag_service=getattr(app.state, "rag_service", None),
        smtp_factory=getattr(app.state, "ai_sales_test_smtp_factory", None),
        http_transport=getattr(app.state, "ai_sales_test_transport", None),
    )


# =============================================================================
# 5. WhatsApp Business Cloud Webhook Handler (HMAC-SHA256 + FORCE RLS + PDPL)
# =============================================================================


class AISalesWhatsAppWebhookHandler:
    """Verifies Meta WhatsApp Cloud webhooks and routes inbound messages inside FORCE RLS."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        sales_service: AISalesService,
        auth_service: AuthService | None = None,
        alert_dispatcher: AISalesAlertDispatcher | None = None,
    ) -> None:
        self._sf = session_factory
        self._sales = sales_service
        self._auth = auth_service
        self._alerts = alert_dispatcher or AISalesAlertDispatcher(session_factory, auth_service=auth_service)

    async def _resolve_org_id(self, org_slug: str) -> UUID:
        slug = org_slug.strip().lower()
        async with unscoped_transaction(self._sf) as session:
            org_id = (
                await session.execute(
                    select(Organization.id).where(Organization.slug == slug, Organization.is_active.is_(True))
                )
            ).scalar_one_or_none()
        if org_id is None:
            raise AppError("ai_sales.org_not_found", status_code=404)
        return org_id

    async def verify_challenge(self, *, org_slug: str, mode: str, verify_token: str, challenge: str) -> str:
        org_id = await self._resolve_org_id(org_slug)
        secrets = await AISalesSettingsService(self._sf).load_provider_secrets(org_id, self._auth)
        expected = str(secrets.get("whatsapp_verify_token") or "").strip()
        if mode != "subscribe" or not expected or not hmac.compare_digest(verify_token.strip(), expected):
            raise AppError("ai_sales.whatsapp_webhook_forbidden", status_code=403)
        return challenge

    @staticmethod
    def verify_signature(raw_body: bytes, signature_header: str, app_secret: str) -> bool:
        sig = (signature_header or "").strip()
        if not sig.startswith("sha256=") or not app_secret:
            return False
        expected = "sha256=" + hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    @staticmethod
    def _extract_inbound_messages(payload: dict[str, Any]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for entry in payload.get("entry") or []:
            for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
                val = change.get("value") if isinstance(change, dict) else None
                for msg in (val.get("messages") or []) if isinstance(val, dict) else []:
                    if not isinstance(msg, dict):
                        continue
                    sender = re.sub(r"\D+", "", str(msg.get("from") or ""))
                    body = str(((msg.get("text") or {}).get("body")) or "").strip()
                    if sender and body:
                        out.append((sender, body))
        return out

    async def handle_inbound_webhook(
        self,
        *,
        org_slug: str,
        raw_body: bytes,
        signature_header: str = "",
    ) -> dict[str, Any]:
        org_id = await self._resolve_org_id(org_slug)
        secrets = await AISalesSettingsService(self._sf).load_provider_secrets(org_id, self._auth)
        app_secret = str(secrets.get("whatsapp_app_secret") or "").strip()
        if not app_secret:
            raise AppError("ai_sales.whatsapp_secret_not_configured", status_code=403)
        if not self.verify_signature(raw_body, signature_header, app_secret):
            raise AppError("ai_sales.whatsapp_invalid_signature", status_code=403)

        try:
            payload = json.loads(raw_body.decode("utf-8") or "{}")
        except ValueError as exc:
            raise AppError("ai_sales.whatsapp_invalid_json", status_code=400) from exc

        inbound_items = self._extract_inbound_messages(payload)
        actor = _system_actor(org_id)
        processed = 0
        unmatched = 0

        async with tenant_transaction(org_id, self._sf) as session:
            dms = (await session.execute(select(LeadDecisionMaker).limit(500))).scalars().all()
            phone_to_lead = {
                re.sub(r"\D+", "", str(d.phone or ""))[-9:]: d.lead_id
                for d in dms
                if re.sub(r"\D+", "", str(d.phone or ""))
            }

        for sender_digits, text_body in inbound_items:
            lead_id = phone_to_lead.get(sender_digits[-9:])
            if lead_id is None:
                unmatched += 1
                continue
            res = await self._sales.process_inbound_reply(
                actor=actor, lead_id=lead_id, body=text_body, channel="whatsapp"
            )
            processed += 1
            if res["classification"]["intent"] == "positive_interest":
                await self._alerts.send_alert(
                    org_id=org_id,
                    event_kind="hot_reply",
                    title="Hot WhatsApp Reply Received",
                    message=f"WhatsApp reply from +{sender_digits}: {text_body[:200]}",
                    metadata={"lead_id": str(lead_id), "channel": "whatsapp"},
                )
            elif res["classification"].get("requires_hitl"):
                await self._alerts.send_alert(
                    org_id=org_id,
                    event_kind="hitl_pending",
                    title="Enterprise / Pricing WhatsApp Reply Needs Approval",
                    message=f"HITL triggered for +{sender_digits}: {text_body[:200]}",
                    metadata={"lead_id": str(lead_id), "channel": "whatsapp"},
                )
        return {"status": "ok", "processed": processed, "unmatched": unmatched}


def register_ai_sales_worker_handlers(app: Any) -> None:
    """Register all 4 AI Sales background worker actions on `app.state.automation_engine`."""
    automation = getattr(app.state, "automation_engine", None)
    if automation is None:
        return

    async def _handle_imap_poll(
        org_id: UUID, actor_id: UUID | None, action_cfg: dict[str, Any], _payload: dict[str, Any], _trigger: str
    ) -> tuple[str, dict[str, Any]]:
        alerts = AISalesAlertDispatcher(
            app.state.session_factory,
            auth_service=getattr(app.state, "auth_service", None),
            transport=getattr(app.state, "ai_sales_test_transport", None),
        )
        worker = AISalesImapPollerWorker(
            app.state.session_factory,
            sales_service=_build_sales_service_from_app(app),
            auth_service=getattr(app.state, "auth_service", None),
            alert_dispatcher=alerts,
            imap_factory=getattr(app.state, "ai_sales_test_imap_factory", None),
        )
        res = await worker.poll_org_inbox(
            org_id=org_id,
            actor_id=actor_id,
            max_messages=int(action_cfg.get("max_messages") or 25),
            min_outbound_sample=int(action_cfg.get("min_outbound_sample") or 3),
        )
        return "succeeded", res

    async def _handle_sequence_drip(
        org_id: UUID, actor_id: UUID | None, action_cfg: dict[str, Any], _payload: dict[str, Any], _trigger: str
    ) -> tuple[str, dict[str, Any]]:
        worker = AISalesSequenceDripWorker(
            app.state.session_factory,
            sales_service=_build_sales_service_from_app(app),
        )
        now_override = action_cfg.get("now_utc")
        parsed_now = datetime.fromisoformat(str(now_override)) if now_override else None
        res = await worker.run_org_drip(
            org_id=org_id,
            actor_id=actor_id,
            now_utc=parsed_now,
            max_sends=int(action_cfg.get("max_sends") or 20),
        )
        return "succeeded", res

    async def _handle_run_campaign(
        org_id: UUID, actor_id: UUID | None, action_cfg: dict[str, Any], _payload: dict[str, Any], _trigger: str
    ) -> tuple[str, dict[str, Any]]:
        camp_raw = str(action_cfg.get("campaign_id") or "").strip()
        if not camp_raw:
            raise AppError("ai_sales.missing_campaign_id", status_code=422)
        studio = AISalesStudioService(
            app.state.session_factory,
            event_bus=app.state.event_bus,
            chatter=getattr(app.state, "chatter_service", None),
            sequences=getattr(app.state, "sequence_service", None),
            agent_runtime=getattr(app.state, "agent_runtime", None),
        )
        run = await studio.execute_workflow_run(
            actor=_system_actor(org_id, actor_id),
            campaign_id=UUID(camp_raw),
            auth_service=getattr(app.state, "auth_service", None),
            http_transport=getattr(app.state, "ai_sales_test_transport", None),
        )
        if run.get("status") == "waiting_human" and int(run.get("qualified_count") or 0) > 0:
            alerts = AISalesAlertDispatcher(
                app.state.session_factory,
                auth_service=getattr(app.state, "auth_service", None),
                transport=getattr(app.state, "ai_sales_test_transport", None),
            )
            await alerts.send_alert(
                org_id=org_id,
                event_kind="hitl_pending",
                title=f"Campaign HITL Approval Needed: {run.get('campaign_name')}",
                message=f"Qualified {run.get('qualified_count')} leads waiting for human review.",
                metadata={"run_id": run.get("id"), "campaign_id": camp_raw},
            )
        return "succeeded", run

    async def _handle_send_alert(
        org_id: UUID, _actor_id: UUID | None, action_cfg: dict[str, Any], payload: dict[str, Any], _trigger: str
    ) -> tuple[str, dict[str, Any]]:
        alerts = AISalesAlertDispatcher(
            app.state.session_factory,
            auth_service=getattr(app.state, "auth_service", None),
            transport=getattr(app.state, "ai_sales_test_transport", None),
        )
        res = await alerts.send_alert(
            org_id=org_id,
            event_kind=str(action_cfg.get("event_kind") or "hot_reply"),
            title=str(action_cfg.get("title") or "AI Sales Alert"),
            message=str(action_cfg.get("message") or payload.get("company_name") or "New event"),
            metadata=payload,
        )
        return "succeeded", res

    async def _handle_odoo_sync(
        org_id: UUID, actor_id: UUID | None, _action_cfg: dict[str, Any], _payload: dict[str, Any], _trigger: str
    ) -> tuple[str, dict[str, Any]]:
        studio = AISalesStudioService(
            app.state.session_factory,
            event_bus=app.state.event_bus,
            chatter=getattr(app.state, "chatter_service", None),
            sequences=getattr(app.state, "sequence_service", None),
            agent_runtime=getattr(app.state, "agent_runtime", None),
        )
        res = await studio.sync_leads_from_odoo(
            actor=_system_actor(org_id, actor_id),
            auth_service=getattr(app.state, "auth_service", None),
            transport=getattr(app.state, "odoo_test_transport", None),
            xmlrpc_executor=getattr(app.state, "odoo_test_xmlrpc_executor", None),
        )
        return "succeeded", res

    automation.register_action_handler("ai_sales.imap_poll", _handle_imap_poll)
    automation.register_action_handler("ai_sales.sequence_drip", _handle_sequence_drip)
    automation.register_action_handler("ai_sales.run_campaign", _handle_run_campaign)
    automation.register_action_handler("ai_sales.send_alert", _handle_send_alert)
    automation.register_action_handler("ai_sales.odoo_sync", _handle_odoo_sync)


# Keep optional typing imports explicitly referenced for static analyzers
_TYPE_REFS: tuple[Any, ...] = (
    ChatterService,
    DurableAgentRuntime,
    EventBus,
    HybridRAGService,
    LiteLLMGateway,
    SequenceService,
)
