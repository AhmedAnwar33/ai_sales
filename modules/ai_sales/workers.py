"""Background workers facade for `modules/ai_sales`.

Submodules:
- `worker_alerts.py`   — Telegram & SSRF-guarded Generic Webhook alerts + MIME/actor helpers
- `worker_imap.py`     — IMAP4_SSL reply/bounce/OOO poller with PDPL auto-suppression & auto-pause
- `worker_drip.py`     — Sequence drip sender (Day 0/3/7) & `ScheduledJob` campaign bridge
- `worker_whatsapp.py` — WhatsApp Cloud HMAC-SHA256 webhook handler & AutomationEngine registration
"""

from __future__ import annotations

from modules.ai_sales.worker_alerts import (
    AISalesAlertDispatcher,
    _decode_mime_header,
    _extract_email_body,
    _system_actor,
)
from modules.ai_sales.worker_drip import (
    AISalesCampaignSchedulerBridge,
    AISalesSequenceDripWorker,
)
from modules.ai_sales.worker_imap import AISalesImapPollerWorker
from modules.ai_sales.worker_whatsapp import (
    AISalesWhatsAppWebhookHandler,
    _build_sales_service_from_app,
    register_ai_sales_worker_handlers,
)

__all__ = [
    "AISalesAlertDispatcher",
    "AISalesCampaignSchedulerBridge",
    "AISalesImapPollerWorker",
    "AISalesSequenceDripWorker",
    "AISalesWhatsAppWebhookHandler",
    "_build_sales_service_from_app",
    "_decode_mime_header",
    "_extract_email_body",
    "_system_actor",
    "register_ai_sales_worker_handlers",
]
