"""RFC 8058 HMAC-SHA256 one-click unsubscribe token generation & constant-time verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from uuid import UUID

from framework.kernel.errors import AppError


def make_unsubscribe_token(*, org_id: UUID, lead_id: UUID, email: str, secret: str) -> str:
    """Create a tamper-proof HMAC-SHA256 RFC 8058 one-click unsubscribe token."""
    raw_payload = json.dumps(
        {"o": str(org_id), "l": str(lead_id), "e": email.strip().lower()},
        separators=(",", ":"),
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw_payload).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()[:24]
    return f"{b64}.{sig}"


def verify_unsubscribe_token(token: str, *, secret: str) -> tuple[UUID, UUID, str]:
    """Verify an RFC 8058 unsubscribe token in constant time and return (org_id, lead_id, email)."""
    parts = (token or "").strip().split(".")
    if len(parts) != 2:
        raise AppError("ai_sales.invalid_unsubscribe_token", status_code=400)
    b64, sig = parts
    expected = hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected):
        raise AppError("ai_sales.invalid_unsubscribe_token", status_code=403)
    padded = b64 + "=" * (-len(b64) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        return UUID(str(data["o"])), UUID(str(data["l"])), str(data.get("e") or "").strip().lower()
    except Exception as exc:  # noqa: BLE001
        raise AppError("ai_sales.invalid_unsubscribe_token", status_code=400) from exc
