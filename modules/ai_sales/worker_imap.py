"""IMAP4_SSL reply/bounce/OOO poller worker with PDPL suppression & bounce-rate auto-pause."""

from __future__ import annotations

import asyncio
import email
import imaplib
from collections.abc import Callable
from email.utils import parseaddr
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService
from modules.ai_sales.adapters import detect_bounce_or_ooo
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesLead,
    SalesPDPLRecord,
    SalesTenantSettings,
)
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.ai_sales.worker_alerts import (
    AISalesAlertDispatcher,
    _decode_mime_header,
    _extract_email_body,
    _system_actor,
)

logger = structlog.get_logger(__name__)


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
            except Exception as exc:  # noqa: BLE001
                logger.debug("imap_logout_ignored", error=str(exc))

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
