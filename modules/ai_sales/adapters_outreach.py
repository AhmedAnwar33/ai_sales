"""Stage 7 outreach channels, bounce/OOO detection & Stage 5/8 LLM/CRM handover adapters."""

from __future__ import annotations

import asyncio
import html as html_lib
import os
import re
import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any

import httpx
import structlog

from modules.ai_sales.adapters_registry import adapter_registry

logger = structlog.get_logger(__name__)

_BOUNCE_MARKERS = ("550 ", "5.1.1", "user unknown", "address rejected", "undeliverable", "mailbox unavailable")
_OOO_MARKERS = ("out of office", "automatic reply", "auto-reply", "خارج المكتب", "في إجازة", "رد تلقائي")


@adapter_registry.register(
    "email_1to1",
    stage=7,
    category="channel",
    label_key="ai_sales.provider_email_1to1",
    tier="free",
    secret_field="smtp_password",
    feature_flag="feat_channel_email",
)
class Email1to1Dispatcher:
    """Low-volume 1:1 SMTP email dispatcher with RFC 8058 List-Unsubscribe & safe dry-run."""

    def __init__(
        self,
        *,
        smtp_host: str = "",
        smtp_port: int = 587,
        smtp_user: str = "",
        smtp_password: str = "",
        from_email: str = "sales@example.local",
        dry_run: bool = True,
        smtp_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        self.smtp_host = smtp_host.strip()
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user.strip()
        self.smtp_password = smtp_password
        self.from_email = from_email.strip() or "sales@example.local"
        self.dry_run = dry_run
        self._custom_factory = smtp_factory is not None
        self._smtp_factory = smtp_factory or (
            (lambda host, port: smtplib.SMTP_SSL(host, port, timeout=15))
            if int(smtp_port) == 465
            else (lambda host, port: smtplib.SMTP(host, port, timeout=15))
        )

    @staticmethod
    def _compose_bodies(body_text: str, unsubscribe_url: str) -> tuple[str, str]:
        clean_text = (body_text or "").strip()
        if unsubscribe_url:
            plain = f"{clean_text}\n\n---\nلإلغاء الاشتراك / Unsubscribe: {unsubscribe_url}"
        else:
            plain = clean_text
        paragraphs = "".join(
            f"<p style='margin:0 0 12px;line-height:1.6'>{html_lib.escape(line)}</p>"
            for line in clean_text.splitlines()
            if line.strip()
        )
        footer = (
            f"<hr style='border:0;border-top:1px solid #e2e8f0;margin:16px 0'>"
            f"<p style='font-size:12px;color:#64748b;margin:0'>"
            f"<a href='{html_lib.escape(unsubscribe_url, quote=True)}' style='color:#64748b'>"
            f"لإلغاء الاشتراك / Unsubscribe</a></p>"
            if unsubscribe_url
            else ""
        )
        is_rtl = bool(re.search(r"[\u0600-\u06FF]", clean_text))
        direction = "rtl" if is_rtl else "ltr"
        html_body = (
            f"<!doctype html><html><body dir='{direction}' "
            f"style='font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px;color:#0f172a'>"
            f"{paragraphs}{footer}</body></html>"
        )
        return plain, html_body

    async def send(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        unsubscribe_url: str = "",
        in_reply_to: str = "",
        references: str = "",
    ) -> dict[str, Any]:
        from_dom = self.from_email.split("@", 1)[1] if "@" in self.from_email else "example.local"
        msg_id = make_msgid(domain=from_dom)
        plain_body, html_body = self._compose_bodies(body_text, unsubscribe_url)
        effective_refs = references or in_reply_to
        if self.dry_run or not self.smtp_host:
            return {
                "status": "dry_run_logged",
                "channel": "email",
                "to": to_email,
                "message_id": msg_id,
                "unsubscribe_url": unsubscribe_url,
                "in_reply_to": in_reply_to,
                "references": effective_refs,
            }

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.from_email
        msg["To"] = to_email
        msg["Message-ID"] = msg_id
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = effective_refs
        if unsubscribe_url:
            msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        msg.set_content(plain_body)
        msg.add_alternative(html_body, subtype="html")

        def _sync_send() -> None:
            with self._smtp_factory(self.smtp_host, self.smtp_port) as server:
                if int(self.smtp_port) != 465 and hasattr(server, "starttls"):
                    server.starttls()
                if self.smtp_user and self.smtp_password:
                    server.login(self.smtp_user, self.smtp_password)
                server.send_message(msg)

        await asyncio.to_thread(_sync_send)
        return {
            "status": "sent",
            "channel": "email",
            "to": to_email,
            "message_id": msg_id,
            "smtp_mode": "ssl_465" if int(self.smtp_port) == 465 else "starttls",
            "unsubscribe_url": unsubscribe_url,
            "in_reply_to": in_reply_to,
            "references": effective_refs,
        }


@adapter_registry.register(
    "linkedin_assisted",
    stage=7,
    category="channel",
    label_key="ai_sales.provider_linkedin",
    tier="free",
    secret_field="linkedin_token",
    feature_flag="feat_channel_linkedin",
)
class LinkedInAssistedAdapter:
    """Compliant Human-Assisted LinkedIn queue (AI drafts, human sends)."""

    async def send(self, *, to_profile: str, body_text: str) -> dict[str, Any]:
        _ = body_text
        return {"status": "queued_for_human_send", "channel": "linkedin", "to": to_profile}


@adapter_registry.register(
    "whatsapp_optin",
    stage=7,
    category="channel",
    label_key="ai_sales.provider_whatsapp",
    tier="free",
    secret_field="whatsapp_token",
    feature_flag="feat_channel_whatsapp",
)
class WhatsAppOptInAdapter:
    """PDPL strict Opt-In-only WhatsApp Business Cloud API v21.0 adapter."""

    def __init__(
        self,
        *,
        access_token: str = "",
        phone_number_id: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.access_token = (access_token or os.environ.get("WHATSAPP_TOKEN", "")).strip()
        self.phone_number_id = (phone_number_id or os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")).strip()
        self._transport = transport

    async def send(self, *, phone: str, body_text: str, consent_verified: bool = False) -> dict[str, Any]:
        if not consent_verified:
            return {"status": "blocked_pdpl_no_opt_in", "channel": "whatsapp", "to": phone}
        if not self.access_token or not self.phone_number_id:
            return {"status": "dry_run_logged", "channel": "whatsapp", "to": phone}
        digits = re.sub(r"\D+", "", phone or "")
        if not digits:
            return {"status": "failed", "channel": "whatsapp", "to": phone, "detail": "invalid_phone"}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=12.0) as client:
                resp = await client.post(
                    f"https://graph.facebook.com/v21.0/{self.phone_number_id}/messages",
                    headers={
                        "Authorization": f"Bearer {self.access_token}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "messaging_product": "whatsapp",
                        "to": digits,
                        "type": "text",
                        "text": {"body": body_text[:4096]},
                    },
                )
                if resp.status_code < 400:
                    msgs = resp.json().get("messages") or []
                    mid = str(msgs[0].get("id") or "") if msgs and isinstance(msgs[0], dict) else ""
                    return {"status": "sent", "channel": "whatsapp", "to": phone, "provider_message_id": mid}
                return {"status": "failed", "channel": "whatsapp", "to": phone, "http_status": resp.status_code}
        except Exception as exc:  # noqa: BLE001
            logger.warning("whatsapp_cloud_send_failed", to=phone, error=str(exc))
            return {"status": "failed", "channel": "whatsapp", "to": phone, "detail": str(exc)}


def detect_bounce_or_ooo(subject: str, body: str, sender: str = "") -> str | None:
    """Detect hard bounces and out-of-office auto-replies from inbound email metadata."""
    combined = f"{sender} {subject} {body}".lower()
    if any(m in combined for m in _BOUNCE_MARKERS):
        return "hard_bounce"
    if any(m in combined for m in _OOO_MARKERS):
        return "out_of_office"
    return None


@adapter_registry.register(
    "odoo19_enterprise",
    stage=8,
    category="crm",
    label_key="ai_sales.provider_odoo19",
    tier="crm",
    secret_field="odoo_connection",
    feature_flag="feat_odoo19_crm_sync",
)
class Odoo19CRMAdapterRef:
    """Marker spec pointing to `modules.odoo_connector.client.OdooConnectorClient`."""


@adapter_registry.register(
    "hubspot",
    stage=8,
    category="crm",
    label_key="ai_sales.provider_hubspot",
    tier="key",
    secret_field="hubspot_access_token",
)
class HubSpotCRMAdapter:
    """Swappable HubSpot CRM deals adapter proving multi-CRM extensibility."""

    def __init__(self, access_token: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.access_token = (access_token or os.environ.get("HUBSPOT_ACCESS_TOKEN", "")).strip()
        self._transport = transport

    async def create_deal(self, *, deal_name: str, description: str) -> dict[str, Any]:
        if not self.access_token:
            return {"external_id": f"HS-PREVIEW-{abs(hash(deal_name)) % 99999}", "mode": "preview_no_token"}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=15.0) as client:
                resp = await client.post(
                    "https://api.hubapi.com/crm/v3/objects/deals",
                    headers={"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"},
                    json={"properties": {"dealname": deal_name, "description": description}},
                )
                if resp.status_code < 400:
                    return {"external_id": str(resp.json().get("id") or "hs-ok"), "mode": "live_hubspot"}
                logger.warning("hubspot_create_deal_http_error", status=resp.status_code, deal_name=deal_name)
        except Exception as exc:  # noqa: BLE001
            logger.warning("hubspot_create_deal_failed", deal_name=deal_name, error=str(exc))
        return {"external_id": f"HS-FALLBACK-{abs(hash(deal_name)) % 99999}", "mode": "fallback"}


@adapter_registry.register(
    "gemini_llm",
    stage=5,
    category="llm",
    label_key="ai_sales.provider_gemini_llm",
    tier="key",
    secret_field="gemini_api_key",
)
class GeminiLLMGatewayRef:
    """Marker spec for Gemini / LiteLLM AI scoring & drafting key stored in Tenant Vault."""


@adapter_registry.register(
    "local_only",
    stage=8,
    category="crm",
    label_key="ai_sales.provider_local_only",
    tier="free",
    secret_field="local_workspace_note",
)
class LocalWorkspaceCRMRef:
    """Local Kanban & Inbox workspace mode ($0, no external CRM)."""
