from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import DateTime, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import NullPool

from framework.runtime.config import Settings, get_settings

# Explicit 7-table allowlist exempt from tenant FORCE RLS (verified by CI RLS Coverage Guard!)
GLOBAL_TABLES: frozenset[str] = frozenset(
    {
        "users",
        "organizations",
        "memberships",
        "refresh_tokens",
        "alembic_version",
        "auth_login_attempts",
        "core_module_states",
    }
)


class CoreBase(DeclarativeBase):
    """Canonical SQLAlchemy 2.0 declarative base for platform core and module models."""


class TenantMixin:
    """Mandatory mixin for all tenant-scoped tables (enforced by FORCE RLS on app.org_id)."""

    org_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


def make_async_engine(url: str | None = None, *, cfg: Settings | None = None) -> AsyncEngine:
    active = cfg or get_settings()
    target_url = url or active.database_url
    if active.app_env.lower() in {"development", "test"}:
        return create_async_engine(target_url, poolclass=NullPool)
    return create_async_engine(target_url, pool_pre_ping=True, pool_size=10, max_overflow=10)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


@asynccontextmanager
async def tenant_transaction(
    org_id: UUID | str,
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Transaction-scoped PostgreSQL FORCE RLS context (PgBouncer Transaction Mode safe)."""
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                text("SELECT set_config('app.org_id', :org_id, true)"),
                {"org_id": str(org_id)},
            )
            yield session


@asynccontextmanager
async def unscoped_transaction(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Transaction without app.org_id (for global identity tables or negative RLS tests)."""
    async with session_factory() as session:
        async with session.begin():
            yield session


@asynccontextmanager
async def admin_transaction(
    admin_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Dedicated superadmin BYPASSRLS session for /admin Starlette-Admin only."""
    async with admin_session_factory() as session:
        async with session.begin():
            yield session
