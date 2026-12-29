from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette_admin.auth import AdminUser, AuthProvider
from starlette_admin.contrib.sqla import Admin, ModelView
from starlette_admin.exceptions import FormValidationError, LoginFailed
from starlette_admin.fields import EnumField

from framework.runtime.config import Settings
from framework.runtime.db import admin_transaction, make_async_engine, make_session_factory
from framework.security.models import Membership, Organization, User
from framework.security.passwords import hash_password, verify_password

_ORG_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_VALID_ROLES = ("tenant_admin", "manager", "member", "viewer")


class SuperAdminAuthProvider(AuthProvider):
    """Restrict /admin strictly to active platform superadmins (is_superadmin=True)."""

    def __init__(self, admin_session_factory: async_sessionmaker[AsyncSession]) -> None:
        super().__init__()
        self._admin_sf = admin_session_factory

    async def login(
        self,
        username: str,
        password: str,
        remember_me: bool,
        request: Request,
    ) -> Response | None:
        norm_email = username.strip().lower()
        async with admin_transaction(self._admin_sf) as session:
            user = (await session.execute(select(User).where(User.email == norm_email))).scalar_one_or_none()
            if (
                user is None
                or not user.is_active
                or not user.is_superadmin
                or not verify_password(password, user.password_hash)
            ):
                raise LoginFailed("Superadmin credentials required")
            request.session["admin_user_id"] = str(user.id)
            request.session["admin_email"] = user.email
        return None

    async def logout(self, request: Request) -> Response | None:
        request.session.clear()
        return None

    async def authenticate(self, request: Request) -> AdminUser | None:
        email = request.session.get("admin_email")
        if not email:
            return None
        return AdminUser(username=str(email))


class SafeModelView(ModelView):
    """Convert database IntegrityErrors into clean user-facing FormValidationErrors (never raw 500)."""

    async def handle_exception(self, request: Request, exc: Exception) -> None:
        if isinstance(exc, IntegrityError):
            msg = str(getattr(exc, "orig", exc))
            if "uq_memberships_user_org" in msg:
                raise FormValidationError({"user": "This user already has a membership in the selected organization."})
            if "organizations_slug_key" in msg or "slug" in msg.lower():
                raise FormValidationError({"slug": "An organization with this slug already exists."})
            if "users_email_key" in msg or "email" in msg.lower():
                raise FormValidationError({"email": "A user with this email already exists."})
            raise FormValidationError({"_": f"Database constraint violation: {msg.splitlines()[0]}"})
        await super().handle_exception(request, exc)


class OrganizationAdminView(SafeModelView):
    fields = [
        "id",
        "slug",
        "name",
        "plan_tier",
        "default_locale",
        "timezone",
        "currency",
        "logo_url",
        "domain",
        "max_users",
        "ai_monthly_budget_usd",
        "settings_json",
        "is_active",
        "created_at",
        "updated_at",
    ]
    exclude_fields_from_list = ["logo_url", "domain", "settings_json", "updated_at"]
    exclude_fields_from_create = ["id", "created_at", "updated_at"]
    exclude_fields_from_edit = ["id", "created_at", "updated_at"]

    async def validate(self, request: Request, data: dict[str, Any]) -> None:
        errors: dict[str | int, Any] = {}
        slug = str(data.get("slug") or "").strip().lower()
        name = str(data.get("name") or "").strip()
        if not slug or not _ORG_SLUG_RE.match(slug):
            errors["slug"] = "Slug must be lowercase letters, numbers, and hyphens (e.g. acme-eg)."
        if len(name) < 2:
            errors["name"] = "Organization name must be at least 2 characters."
        if errors:
            raise FormValidationError(errors)
        data["slug"] = slug
        data["name"] = name
        await super().validate(request, data)


class UserAdminView(SafeModelView):
    fields = [
        "id",
        "email",
        "full_name",
        "password_hash",
        "phone",
        "avatar_url",
        "locale",
        "timezone",
        "default_organization",
        "allowed_organizations",
        "memberships",
        "mfa_enabled",
        "is_active",
        "is_superadmin",
        "email_verified_at",
        "last_login_at",
        "created_at",
        "updated_at",
    ]
    exclude_fields_from_list = [
        "password_hash",
        "avatar_url",
        "timezone",
        "memberships",
        "mfa_enabled",
        "email_verified_at",
        "updated_at",
    ]
    exclude_fields_from_detail = ["password_hash"]
    exclude_fields_from_create = ["id", "allowed_organizations", "memberships", "last_login_at", "created_at", "updated_at"]
    exclude_fields_from_edit = ["id", "allowed_organizations", "memberships", "last_login_at", "created_at", "updated_at"]

    async def validate(self, request: Request, data: dict[str, Any]) -> None:
        errors: dict[str | int, Any] = {}
        email = str(data.get("email") or "").strip().lower()
        full_name = str(data.get("full_name") or "").strip()
        pwd = str(data.get("password_hash") or "").strip()
        if "@" not in email or "." not in email.split("@")[-1]:
            errors["email"] = "Please enter a valid email address."
        if len(full_name) < 2:
            errors["full_name"] = "Full name must be at least 2 characters."
        is_create = request.url.path.endswith("/create")
        if is_create and not pwd:
            errors["password_hash"] = "Password is required."
        if errors:
            raise FormValidationError(errors)
        data["email"] = email
        data["full_name"] = full_name
        if pwd and not pwd.startswith("$argon2"):
            data["password_hash"] = hash_password(pwd)
        await super().validate(request, data)

    async def before_edit(self, request: Request, data: dict[str, Any], obj: Any) -> None:
        if not str(data.get("password_hash") or "").strip():
            data["password_hash"] = obj.password_hash
        await super().before_edit(request, data, obj)


class MembershipAdminView(SafeModelView):
    fields = [
        "id",
        "user",
        "organization",
        EnumField("role", choices=[(r, r) for r in _VALID_ROLES], required=True),
        "job_title",
        "department",
        "invited_by",
        "is_active",
        "created_at",
        "updated_at",
    ]
    exclude_fields_from_create = ["id", "created_at", "updated_at"]
    exclude_fields_from_edit = ["id", "created_at", "updated_at"]

    async def validate(self, request: Request, data: dict[str, Any]) -> None:
        errors: dict[str | int, Any] = {}
        if not data.get("user"):
            errors["user"] = "Please select a user."
        if not data.get("organization"):
            errors["organization"] = "Please select an organization."
        role = str(data.get("role") or "").strip()
        if role not in _VALID_ROLES:
            errors["role"] = f"Role must be one of: {', '.join(_VALID_ROLES)}."
        if errors:
            raise FormValidationError(errors)
        await super().validate(request, data)


def mount_admin(app, cfg: Settings) -> AsyncEngine:  # type: ignore[no-untyped-def]
    """
    Mount isolated Starlette-Admin at /admin using dedicated DATABASE_ADMIN_URL
    so the tenant runtime engine (DATABASE_URL / NOBYPASSRLS) is never shared.
    """
    admin_engine = make_async_engine(cfg.database_admin_url, cfg=cfg)
    admin_sf = make_session_factory(admin_engine)
    admin = Admin(
        admin_engine,
        title="AI-First Platform Admin",
        base_url="/admin",
        auth_provider=SuperAdminAuthProvider(admin_sf),
        secret_key=cfg.jwt_secret,
        middlewares=[
            Middleware(
                SessionMiddleware,
                secret_key=cfg.jwt_secret,
                same_site="lax",
                https_only=cfg.is_strict_env,
            )
        ],
    )
    admin.add_view(OrganizationAdminView(Organization, icon="fa fa-building", menu_label="Organizations"))
    admin.add_view(UserAdminView(User, icon="fa fa-users", menu_label="Users"))
    admin.add_view(MembershipAdminView(Membership, icon="fa fa-id-badge", menu_label="Memberships"))
    admin.mount_to(app)
    return admin_engine
