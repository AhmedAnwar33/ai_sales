from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse

from framework.i18n.catalogs import I18nService
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.loader import ModuleLoader
from framework.security.service import AuthService
from framework.web.auth_deps import ACCESS_COOKIE_NAME, get_auth_service, require_permission
from framework.web.routes_web import (
    _redirect_to_login,
    _render_dual_mode,
    _try_resolve_web_ctx,
    sanitize_next_url,
)

router = APIRouter(include_in_schema=False)

_CORE_PERMISSION_GROUPS: list[dict[str, Any]] = [
    {
        "key": "core_security",
        "title_key": "perm.group_core",
        "fallback_title": "Core & Security",
        "icon": "ti-shield-lock",
        "permissions": [
            "users:read",
            "users:write",
            "roles:read",
            "roles:write",
            "api_keys:read",
            "api_keys:write",
            "secrets:read",
            "secrets:write",
            "audit:read",
        ],
    },
    {
        "key": "ai_engine",
        "title_key": "perm.group_ai",
        "fallback_title": "AI Engineering Engine",
        "icon": "ti-sparkles",
        "permissions": ["agents:run", "hitl:approve"],
    },
]


def build_permission_catalog(
    module_loader: ModuleLoader,
    i18n: I18nService,
    locale: str,
) -> list[dict[str, Any]]:
    """Dynamically build Odoo-style module access rights sections from Core + active modules."""
    groups: list[dict[str, Any]] = []
    for base in _CORE_PERMISSION_GROUPS:
        translated = i18n.gettext(base["title_key"], locale=locale)
        groups.append(
            {
                "key": base["key"],
                "title": base["fallback_title"] if translated == base["title_key"] else translated,
                "icon": base["icon"],
                "permissions": list(base["permissions"]),
            }
        )

    for mod in module_loader.loaded_modules():
        if not mod.manifest.permissions:
            continue
        first_action = mod.manifest.actions[0] if mod.manifest.actions else None
        raw_title = (
            i18n.gettext(first_action.title_key, locale=locale)
            if first_action
            else mod.name.replace("_", " ").title()
        )
        groups.append(
            {
                "key": mod.name,
                "title": raw_title,
                "icon": first_action.icon if first_action else "ti-puzzle",
                "permissions": list(mod.manifest.permissions),
            }
        )
    return groups


async def _render_user_form_page(
    request: Request,
    *,
    ctx: OrgContext,
    target_user_id: UUID | None,
) -> Response:
    auth_service: AuthService = request.app.state.auth_service
    i18n: I18nService = request.app.state.i18n
    module_loader: ModuleLoader = request.app.state.module_loader
    locale = getattr(request.state, "locale", "ar")

    profile = await auth_service.get_user_access_profile(actor=ctx, target_user_id=target_user_id)
    perm_groups = build_permission_catalog(module_loader, i18n, locale)
    users_label = i18n.gettext("nav.users", locale=locale)
    is_create = target_user_id is None
    page_label = (
        i18n.gettext("ui.new_record", locale=locale)
        if is_create
        else (profile["user"]["full_name"] or profile["user"]["email"])
    )
    current_path = "/app/users/new" if is_create else f"/app/users/{target_user_id}"

    return await _render_dual_mode(
        request,
        ctx=ctx,
        content_template="views/user_form.html",
        page_title=f"{page_label} — {users_label}",
        active_slug="users",
        breadcrumbs=[
            {"label": i18n.gettext("nav.dashboard", locale=locale), "url": "/app"},
            {"label": users_label, "url": "/app/users"},
            {"label": page_label, "url": current_path},
        ],
        extra_context={
            "form_mode": "create" if is_create else "detail",
            "profile": profile,
            "permission_groups": perm_groups,
            "roles_list": ("tenant_admin", "manager", "member", "viewer"),
            "form_action": current_path,
        },
    )


@router.get("/app/users/new")
async def user_create_form(request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    return await _render_user_form_page(request, ctx=ctx, target_user_id=None)


@router.get("/app/users/{user_id}")
async def user_detail_form(user_id: str, request: Request) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    try:
        uid = UUID(user_id)
    except ValueError as exc:
        raise AppError("users.invalid_id", status_code=400) from exc
    return await _render_user_form_page(request, ctx=ctx, target_user_id=uid)


def _validate_user_form_fields(
    *,
    full_name: str,
    email: str,
    password: str,
    raw_org_ids: list[str],
    is_create: bool,
) -> None:
    errors: list[dict[str, str]] = []
    if len(full_name) < 2:
        errors.append({"field": "full_name", "message": "Full name must be at least 2 characters."})
    if "@" not in email or "." not in email.split("@")[-1]:
        errors.append({"field": "email", "message": "Please enter a valid email address."})
    if is_create and len(password) < 8:
        errors.append({"field": "password", "message": "Password must be at least 8 characters."})
    if not raw_org_ids:
        errors.append({"field": "org_ids", "message": "Please select at least one organization."})
    if errors:
        raise AppError("validation.failed", status_code=422, params={"fields": errors})


def _extract_org_assignments(form: Any, raw_org_ids: list[str]) -> tuple[list[dict[str, str]], UUID]:
    assignments = [
        {
            "org_id": oid,
            "role": str(form.get(f"role_{oid}") or "member"),
            "job_title": str(form.get(f"job_title_{oid}") or ""),
            "department": str(form.get(f"department_{oid}") or ""),
        }
        for oid in raw_org_ids
    ]
    default_org_raw = str(form.get("default_org_id") or raw_org_ids[0])
    default_org_id = UUID(default_org_raw) if default_org_raw in raw_org_ids else UUID(raw_org_ids[0])
    return assignments, default_org_id


def _parse_user_form_payload(
    form: Any,
    *,
    is_create: bool,
) -> tuple[dict[str, Any], list[dict[str, str]], UUID, list[str] | None]:
    full_name = str(form.get("full_name") or "").strip()
    email = str(form.get("email") or "").strip().lower()
    password = str(form.get("password") or "")
    raw_org_ids = [str(v) for v in form.getlist("org_ids") if str(v).strip()]
    _validate_user_form_fields(
        full_name=full_name,
        email=email,
        password=password,
        raw_org_ids=raw_org_ids,
        is_create=is_create,
    )
    org_assignments, default_org_id = _extract_org_assignments(form, raw_org_ids)
    selected_perms = (
        [str(v) for v in form.getlist("perm") if str(v).strip()]
        if form.get("customize_permissions") == "on"
        else None
    )
    user_data = {
        "email": email,
        "full_name": full_name,
        "phone": str(form.get("phone") or "").strip(),
        "locale": str(form.get("locale") or "ar").strip(),
        "timezone_name": str(form.get("timezone") or "Africa/Cairo").strip(),
        "password": password,
        "is_active": form.get("is_active") == "on",
    }
    return user_data, org_assignments, default_org_id, selected_perms


async def _handle_user_form_submit(
    request: Request,
    *,
    ctx: OrgContext,
    target_user_id: UUID | None,
) -> Response:
    form = await request.form()
    user_data, org_assignments, default_org_id, selected_perms = _parse_user_form_payload(
        form,
        is_create=target_user_id is None,
    )
    auth_service: AuthService = request.app.state.auth_service
    saved = await auth_service.save_user_access_profile(
        actor=ctx,
        target_user_id=target_user_id,
        default_org_id=default_org_id,
        org_assignments=org_assignments,
        module_permissions=selected_perms,
        **user_data,
    )
    target = f"/app/users/{saved['user_id']}"
    if request.headers.get("HX-Request", "").lower() == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return RedirectResponse(url=target, status_code=303)


@router.post("/app/users/new")
async def user_create_submit(
    request: Request,
    ctx: OrgContext = Depends(require_permission("users", "write")),
) -> Response:
    return await _handle_user_form_submit(request, ctx=ctx, target_user_id=None)


@router.post("/app/users/{user_id}")
async def user_update_submit(
    user_id: str,
    request: Request,
    ctx: OrgContext = Depends(require_permission("users", "write")),
) -> Response:
    try:
        uid = UUID(user_id)
    except ValueError as exc:
        raise AppError("users.invalid_id", status_code=400) from exc
    return await _handle_user_form_submit(request, ctx=ctx, target_user_id=uid)


@router.post("/switch-org")
async def switch_active_org(
    request: Request,
    org_id: str = Form(...),
    next: str = Form(default="/app"),
    auth_service: AuthService = Depends(get_auth_service),
) -> Response:
    ctx = await _try_resolve_web_ctx(request)
    if ctx is None:
        return _redirect_to_login(request)
    try:
        target_oid = UUID(org_id)
    except ValueError as exc:
        raise AppError("org.invalid_id", status_code=400) from exc

    switched = await auth_service.switch_organization(user_id=ctx.user_id, target_org_id=target_oid)
    safe_next = sanitize_next_url(next, default="/app")
    is_secure = request.app.state.settings.is_strict_env
    response = RedirectResponse(url=safe_next, status_code=303)
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=switched["access_token"],
        httponly=True,
        secure=is_secure,
        samesite="lax",
        path="/",
        max_age=30 * 60,
    )
    return response
