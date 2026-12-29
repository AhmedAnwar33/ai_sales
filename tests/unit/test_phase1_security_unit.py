from __future__ import annotations

from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from framework.kernel.errors import AppError
from framework.runtime.config import Settings
from framework.security.passwords import hash_password, verify_password
from framework.security.rbac import build_enforcer_from_policies
from framework.security.tokens import (
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_opaque_token,
)
from framework.security.vault import SecretVault


@pytest.mark.unit
def test_argon2id_password_hashing_and_verification() -> None:
    hashed = hash_password("StrongPass#2026")
    assert hashed.startswith("$argon2")
    assert verify_password("StrongPass#2026", hashed) is True
    assert verify_password("WrongPass", hashed) is False
    assert verify_password("", hashed) is False


@pytest.mark.unit
def test_jwt_access_token_roundtrip_and_expiry() -> None:
    cfg = Settings(app_env="test", jwt_secret="unit-test-secret-0123456789-abcdef", _env_file=None)
    uid = uuid4()
    oid = uuid4()

    token = create_access_token(user_id=uid, org_id=oid, role="tenant_admin", cfg=cfg)
    claims = decode_access_token(token, cfg=cfg)
    assert claims["sub"] == str(uid)
    assert claims["org_id"] == str(oid)
    assert claims["role"] == "tenant_admin"

    expired = create_access_token(user_id=uid, org_id=oid, role="viewer", expires_minutes=-1, cfg=cfg)
    with pytest.raises(AppError) as exc_info:
        decode_access_token(expired, cfg=cfg)
    assert exc_info.value.code == "auth.token_expired"
    assert exc_info.value.status_code == 401

    with pytest.raises(AppError) as exc_invalid:
        decode_access_token("not.a.valid.jwt", cfg=cfg)
    assert exc_invalid.value.status_code == 401


@pytest.mark.unit
def test_opaque_token_generation_and_hashing() -> None:
    raw = generate_opaque_token("rft_")
    assert raw.startswith("rft_")
    assert len(hash_opaque_token(raw)) == 64
    assert hash_opaque_token(raw) == hash_opaque_token(raw)


@pytest.mark.unit
def test_multifernet_vault_encryption_and_zero_downtime_rotation() -> None:
    key1 = Fernet.generate_key().decode("utf-8")
    key2 = Fernet.generate_key().decode("utf-8")

    vault_v1 = SecretVault(Settings(app_env="test", fernet_master_key=key1, _env_file=None))
    ct_v1 = vault_v1.encrypt_dict({"api_key": "gemini-live-123"})
    assert vault_v1.decrypt_dict(ct_v1) == {"api_key": "gemini-live-123"}

    # Zero-downtime rotation: key2 primary, key1 secondary
    vault_v2 = SecretVault(Settings(app_env="test", fernet_master_key=f"{key2},{key1}", _env_file=None))
    assert vault_v2.decrypt_dict(ct_v1) == {"api_key": "gemini-live-123"}
    ct_v2 = vault_v2.rotate(ct_v1)
    assert ct_v2 != ct_v1

    # After retiring key1, only key2 is required to decrypt rotated ciphertext
    vault_v2_only = SecretVault(Settings(app_env="test", fernet_master_key=key2, _env_file=None))
    assert vault_v2_only.decrypt_dict(ct_v2) == {"api_key": "gemini-live-123"}

    # Strict production guard fails fast if key missing
    prod_vault = SecretVault(Settings(app_env="production", fernet_master_key="", _env_file=None))
    with pytest.raises(RuntimeError, match="FERNET_MASTER_KEY"):
        prod_vault.encrypt_dict({"k": "v"})


@pytest.mark.unit
def test_pycasbin_domain_enforcer_isolates_orgs() -> None:
    enforcer = build_enforcer_from_policies(
        [
            ("tenant_admin", "org-a", "secrets", "write"),
            ("viewer", "org-a", "contacts", "read"),
        ]
    )
    assert enforcer.enforce("tenant_admin", "org-a", "secrets", "write") is True
    assert enforcer.enforce("tenant_admin", "org-b", "secrets", "write") is False
    assert enforcer.enforce("viewer", "org-a", "contacts", "read") is True
    assert enforcer.enforce("viewer", "org-a", "secrets", "write") is False
