from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings


class SecretVault:
    """MultiFernet-backed encryption vault supporting zero-downtime key rotation."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self._cfg = cfg or get_settings()

    def _build_fernet(self) -> MultiFernet:
        raw = (self._cfg.fernet_master_key or "").strip()
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        if keys:
            try:
                return MultiFernet([Fernet(k.encode("utf-8")) for k in keys])
            except Exception as exc:
                raise RuntimeError("Invalid FERNET_MASTER_KEY configured") from exc

        if self._cfg.is_strict_env:
            raise RuntimeError("FERNET_MASTER_KEY must be configured in staging/production")

        # Dev/test deterministic fallback only (never reached in staging/production)
        digest = hashlib.sha256(self._cfg.jwt_secret.encode("utf-8")).digest()
        derived = base64.urlsafe_b64encode(digest)
        return MultiFernet([Fernet(derived)])

    def encrypt_dict(self, data: dict[str, Any]) -> bytes:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return self._build_fernet().encrypt(payload)

    def decrypt_dict(self, ciphertext: bytes) -> dict[str, Any]:
        if not ciphertext:
            return {}
        try:
            plain = self._build_fernet().decrypt(bytes(ciphertext))
            decoded = json.loads(plain.decode("utf-8"))
            return decoded if isinstance(decoded, dict) else {"value": decoded}
        except (InvalidToken, ValueError) as exc:
            raise AppError("vault.decrypt_failed", status_code=500) from exc

    def rotate(self, ciphertext: bytes) -> bytes:
        """Re-encrypt ciphertext under the primary (first) key in FERNET_MASTER_KEY."""
        try:
            return self._build_fernet().rotate(bytes(ciphertext))
        except InvalidToken as exc:
            raise AppError("vault.rotate_failed", status_code=500) from exc
