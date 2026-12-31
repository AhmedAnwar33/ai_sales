"""Security layer: Argon2id auth, JWT/Refresh cookies, Scoped API keys, PyCasbin RBAC, MultiFernet Vault."""

from framework.security.models import (
    ApiKey,
    AuditLog,
    Membership,
    Organization,
    RefreshToken,
    RolePermission,
    TenantSecret,
    User,
)
from framework.security.passwords import hash_password, verify_password
from framework.security.rate_limit import LoginRateLimiter
from framework.security.rbac import DEFAULT_ROLE_PERMISSIONS, CasbinRBACService, build_enforcer_from_policies
from framework.security.service import AuthService
from framework.security.ssrf import SSRFBlockedError, safe_fetch, validate_public_url
from framework.security.tokens import (
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_opaque_token,
)
from framework.security.vault import SecretVault

__all__ = [
    "DEFAULT_ROLE_PERMISSIONS",
    "ApiKey",
    "AuditLog",
    "AuthService",
    "CasbinRBACService",
    "LoginRateLimiter",
    "Membership",
    "Organization",
    "RefreshToken",
    "RolePermission",
    "SSRFBlockedError",
    "SecretVault",
    "TenantSecret",
    "User",
    "build_enforcer_from_policies",
    "create_access_token",
    "decode_access_token",
    "generate_opaque_token",
    "hash_opaque_token",
    "hash_password",
    "safe_fetch",
    "validate_public_url",
    "verify_password",
]
