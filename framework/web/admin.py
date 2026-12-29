from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette_admin.auth import AdminUser, AuthProvider
from starlette_admin.contrib.sqla import Admin, ModelView
from starlette_admin.exceptions import LoginFailed

from framework.runtime.config import Settings
from framework.runtime.db import admin_transaction, make_async_engine, make_session_factory
from framework.security.models import Membership, Organization, User
from framework.security.passwords import verify_password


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
    admin.add_view(ModelView(Organization, menu_label="Organizations"))
    admin.add_view(ModelView(User, menu_label="Users"))
    admin.add_view(ModelView(Membership, menu_label="Memberships"))
    admin.mount_to(app)
    return admin_engine
