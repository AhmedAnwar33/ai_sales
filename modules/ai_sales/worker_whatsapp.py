"""WhatsApp Cloud HMAC-SHA256 webhook handler & AutomationEngine worker registration."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.errors import AppError
from framework.runtime.db import tenant_transaction, unscoped_transaction
from framework.security.models import Organization
from framework.security.service import AuthService
from modules.ai_sales.models import LeadDecisionMaker
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.ai_sales.studio_service import AISalesStudioService
from modules.ai_sales.worker_alerts import AISalesAlertDispatcher, _system_actor
from modules.ai_sales.worker_drip import AISalesSequenceDripWorker
from modules.ai_sales.worker_imap import AISalesImapPollerWorker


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
    """Register all AI Sales background worker actions on `app.state.automation_engine`."""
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
