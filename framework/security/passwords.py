from __future__ import annotations

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

_PASSWORD_HASHER = PasswordHash((Argon2Hasher(),))


def hash_password(plain_password: str) -> str:
    """Hash a password using Argon2id."""
    return _PASSWORD_HASHER.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    if not plain_password or not password_hash:
        return False
    try:
        return _PASSWORD_HASHER.verify(plain_password, password_hash)
    except Exception:
        return False
