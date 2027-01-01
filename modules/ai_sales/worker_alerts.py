"""Shared MIME/actor helpers & Telegram/Webhook alert dispatcher for `modules/ai_sales` workers."""

from __future__ import annotations

import email
from email.header import decode_header
from typing import Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.security.service import AuthService
from framework.security.ssrf import SSRFBlockedError, safe_fetch
from modules.ai_sales.settings_service import AISalesSettingsService

logger = structlog.get_logger(__name__)

_SYSTEM_ACTOR_UUID = UUID("00000000-0000-0000-0000-000000000000")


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
