from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService

REFRESH_COOKIE_NAME = "aifw_refresh_token"
ACCESS_COOKIE_NAME = "aifw_access_token"


def get_auth_service(request: Request) -> AuthService:
    svc: AuthService = request.app.state.auth_service
    return svc


async def get_current_org_context(
    request: Request,
    auth_service: AuthService = Depends(get_auth_service),
) -> OrgContext:
    """Resolve verified OrgContext strictly from Bearer JWT, X-API-Key, or HttpOnly cookie."""
    api_key = request.headers.get("X-API-Key", "").strip()
    if api_key:
        return await auth_service.authenticate_api_key(api_key)

    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.startswith("Bearer "):
        token = auth_header.removeprefix("Bearer ").strip()
        return await auth_service.resolve_bearer_context(token)

    cookie_token = request.cookies.get(ACCESS_COOKIE_NAME, "").strip()
    if cookie_token:
        return await auth_service.resolve_bearer_context(cookie_token)

    raise AppError("auth.missing_credentials", status_code=401)


def require_permission(resource: str, action: str) -> Callable[..., Any]:
    """Dependency enforcing PyCasbin domain RBAC (and scoped API key permissions)."""
    perm_key = f"{resource}:{action}"

    async def _dependency(
        request: Request,
        ctx: OrgContext = Depends(get_current_org_context),
        auth_service: AuthService = Depends(get_auth_service),
    ) -> OrgContext:
        if ctx.is_superadmin:
            return ctx
        if ctx.role == "api_key":
            if perm_key in ctx.permissions or f"{resource}:*" in ctx.permissions or "*:*" in ctx.permissions:
                return ctx
            raise AppError("auth.forbidden_scope", status_code=403, params={"permission": perm_key})

        async with tenant_transaction(ctx.org_id, request.app.state.session_factory) as session:
            allowed = await auth_service.rbac.is_allowed(
                session,
                org_id=ctx.org_id,
                role=ctx.role,
                resource=resource,
                action=action,
                user_id=ctx.user_id,
                is_superadmin=ctx.is_superadmin,
            )
        if not allowed:
            raise AppError("auth.forbidden", status_code=403, params={"permission": perm_key})
        return ctx

    return _dependency
