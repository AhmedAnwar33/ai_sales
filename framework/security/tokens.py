from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import jwt

from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings


def create_access_token(
    *,
    user_id: UUID | str,
    org_id: UUID | str,
    role: str,
    is_superadmin: bool = False,
    expires_minutes: int = 30,
    cfg: Settings | None = None,
) -> str:
    active = cfg or get_settings()
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "org_id": str(org_id),
        "role": role,
        "is_superadmin": is_superadmin,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes),
    }
    return str(jwt.encode(payload, active.jwt_secret, algorithm="HS256"))


def decode_access_token(token: str, *, cfg: Settings | None = None) -> dict[str, Any]:
    active = cfg or get_settings()
    try:
        claims = jwt.decode(token, active.jwt_secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError as exc:
        raise AppError("auth.token_expired", status_code=401) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError("auth.invalid_token", status_code=401) from exc

    if claims.get("type") != "access" or not claims.get("sub") or not claims.get("org_id"):
        raise AppError("auth.invalid_token", status_code=401)
    return dict(claims)


def generate_opaque_token(prefix: str = "rft_") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_opaque_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
