from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from framework.kernel.context import OrgContext
from framework.security.rate_limit import parse_trusted_proxies, resolve_client_ip
from framework.security.service import AuthService
from framework.web.auth_deps import (
    ACCESS_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    get_auth_service,
    get_current_org_context,
    require_permission,
)

router = APIRouter(prefix="/api/v1", tags=["Auth & Org Security"])


class BootstrapOrgReq(BaseModel):
    org_slug: str = Field(min_length=2, max_length=64)
    org_name: str = Field(min_length=2, max_length=160)
    admin_email: str = Field(min_length=5, max_length=255)
    admin_name: str = Field(min_length=2, max_length=160)
    admin_password: str = Field(min_length=8, max_length=128)
    default_locale: str = "ar"


class LoginReq(BaseModel):
    email: str
    password: str
    org_slug: str | None = None


class RefreshReq(BaseModel):
    refresh_token: str | None = None


class CreateUserReq(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    full_name: str = Field(min_length=2, max_length=160)
    password: str = Field(min_length=8, max_length=128)
    role: str = "member"


class CreateApiKeyReq(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: list[str] = Field(min_length=1)
    expires_days: int | None = Field(default=None, ge=1, le=365)


class PutSecretReq(BaseModel):
    value: dict[str, Any]


def _set_auth_cookies(response: Response, *, refresh_token: str, is_secure: bool) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        path="/api/v1/auth",
        max_age=14 * 24 * 3600,
    )


@router.post("/auth/bootstrap")
async def bootstrap_org(
    req: BootstrapOrgReq,
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return await auth_service.bootstrap_organization(
        org_slug=req.org_slug,
        org_name=req.org_name,
        admin_email=req.admin_email,
        admin_name=req.admin_name,
        admin_password=req.admin_password,
        default_locale=req.default_locale,
    )


@router.post("/auth/login")
async def login(
    req: LoginReq,
    request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    trusted = parse_trusted_proxies(request.app.state.settings.trusted_proxy_ips)
    client_ip = resolve_client_ip(
        request.client.host if request.client else None,
        forwarded_for=request.headers.get("X-Forwarded-For"),
        trusted_proxies=trusted,
    )
    result = await auth_service.login(
        email=req.email, password=req.password, org_slug=req.org_slug, client_ip=client_ip
    )
    _set_auth_cookies(response, refresh_token=result["refresh_token"], is_secure=request.app.state.settings.is_strict_env)
    return result


@router.post("/auth/refresh")
async def refresh(
    request: Request,
    response: Response,
    req: RefreshReq | None = None,
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    raw_token = (req.refresh_token if req and req.refresh_token else None) or request.cookies.get(REFRESH_COOKIE_NAME, "")
    result = await auth_service.refresh_session(raw_token)
    _set_auth_cookies(response, refresh_token=result["refresh_token"], is_secure=request.app.state.settings.is_strict_env)
    return result


@router.post("/auth/logout")
async def logout(
    request: Request,
    response: Response,
    req: RefreshReq | None = None,
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, str]:
    raw_token = (req.refresh_token if req and req.refresh_token else None) or request.cookies.get(REFRESH_COOKIE_NAME)
    await auth_service.logout(raw_token)
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/api/v1/auth")
    response.delete_cookie(ACCESS_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.get("/auth/me")
async def auth_me(ctx: OrgContext = Depends(get_current_org_context)) -> dict[str, Any]:
    return {
        "user_id": str(ctx.user_id),
        "org_id": str(ctx.org_id),
        "role": ctx.role,
        "is_superadmin": ctx.is_superadmin,
        "permissions": sorted(ctx.permissions),
    }


@router.post("/org/users")
async def create_org_user(
    req: CreateUserReq,
    ctx: OrgContext = Depends(require_permission("users", "write")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return await auth_service.create_user_in_org(
        actor=ctx, email=req.email, full_name=req.full_name, password=req.password, role=req.role
    )


@router.get("/org/users")
async def list_org_users(
    ctx: OrgContext = Depends(require_permission("users", "read")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return {"users": await auth_service.list_org_users(ctx.org_id)}


@router.get("/org/api-keys")
async def list_api_keys(
    ctx: OrgContext = Depends(require_permission("api_keys", "read")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return {"api_keys": await auth_service.list_api_keys(ctx.org_id)}


@router.post("/org/api-keys")
async def create_api_key(
    req: CreateApiKeyReq,
    ctx: OrgContext = Depends(require_permission("api_keys", "write")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return await auth_service.create_api_key(
        actor=ctx, name=req.name, scopes=req.scopes, expires_days=req.expires_days
    )


@router.delete("/org/api-keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    ctx: OrgContext = Depends(require_permission("api_keys", "write")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    from uuid import UUID

    from framework.kernel.errors import AppError

    try:
        uid = UUID(key_id)
    except ValueError as exc:
        raise AppError("api_keys.invalid_id", status_code=400) from exc
    return await auth_service.revoke_api_key(actor=ctx, key_id=uid)


@router.put("/org/secrets/{namespace}/{secret_key}")
async def put_secret(
    namespace: str,
    secret_key: str,
    req: PutSecretReq,
    ctx: OrgContext = Depends(require_permission("secrets", "write")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return await auth_service.put_secret(actor=ctx, namespace=namespace, secret_key=secret_key, value=req.value)


@router.get("/org/secrets/{namespace}/{secret_key}")
async def get_secret(
    namespace: str,
    secret_key: str,
    ctx: OrgContext = Depends(require_permission("secrets", "read")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return {
        "namespace": namespace,
        "secret_key": secret_key,
        "value": await auth_service.get_secret(org_id=ctx.org_id, namespace=namespace, secret_key=secret_key),
    }


@router.get("/org/audit-logs")
async def list_audit_logs(
    ctx: OrgContext = Depends(require_permission("audit", "read")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    return {"logs": await auth_service.list_audit_logs(ctx.org_id)}
