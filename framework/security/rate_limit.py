"""Sliding-window login rate limiter with optional PostgreSQL multi-worker persistence (`auth_login_attempts`)."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import DateTime, Integer, String, delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from framework.kernel.errors import AppError
from framework.runtime.db import CoreBase, unscoped_transaction


class LoginAttemptBucket(CoreBase):
    """Global authentication lockout bucket shared across all Uvicorn worker processes (zero Redis)."""

    __tablename__ = "auth_login_attempts"

    bucket_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    fail_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


def parse_trusted_proxies(raw: str) -> frozenset[str]:
    return frozenset(part.strip() for part in (raw or "").split(",") if part.strip())


def resolve_client_ip(
    remote_host: str | None,
    *,
    forwarded_for: str | None = None,
    trusted_proxies: frozenset[str] | set[str] = frozenset({"127.0.0.1", "::1"}),
) -> str:
    """
    Resolve the real client IP safely behind reverse proxies (Nginx / Cloud Run).
    Only trusts `X-Forwarded-For` when the direct peer (`remote_host`) is in `trusted_proxies`,
    walking right-to-left past any trusted proxy hops to resist header spoofing.
    """
    peer = (remote_host or "").strip() or "unknown"
    if not forwarded_for or peer not in trusted_proxies:
        return peer
    hops = [h.strip() for h in forwarded_for.split(",") if h.strip()]
    for hop in reversed(hops):
        if hop not in trusted_proxies:
            return hop
    return hops[0] if hops else peer


class LoginRateLimiter:
    """
    Tracks failed authentication attempts per account (email) and per client IP.
    Supports both fast in-memory mode and PostgreSQL multi-worker persistence (`session_factory`).
    Raises HTTP 429 (`auth.rate_limited`) with `retry_after` seconds when limits are exceeded.
    """

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        lockout_seconds: int = 300,
        ip_max_attempts: int = 25,
        window_seconds: int = 300,
        clock: Callable[[], float] | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(1, int(lockout_seconds))
        self.ip_max_attempts = max(self.max_attempts, int(ip_max_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock or time.monotonic
        self._sf = session_factory
        self._account_failures: dict[str, deque[float]] = {}
        self._ip_failures: dict[str, deque[float]] = {}
        self._locked_until: dict[str, float] = {}

    def _prune(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()

    def check_allowed(self, *, email: str, client_ip: str = "unknown") -> None:
        now = self._clock()
        norm_email = email.strip().lower()
        norm_ip = (client_ip or "unknown").strip() or "unknown"

        for key in (f"acct:{norm_email}", f"ip:{norm_ip}"):
            until = self._locked_until.get(key)
            if until is not None:
                if now < until:
                    retry_after = max(1, int(math.ceil(until - now)))
                    raise AppError(
                        "auth.rate_limited",
                        status_code=429,
                        params={"retry_after": retry_after},
                    )
                self._locked_until.pop(key, None)

    def record_failure(self, *, email: str, client_ip: str = "unknown") -> None:
        now = self._clock()
        norm_email = email.strip().lower()
        norm_ip = (client_ip or "unknown").strip() or "unknown"

        acct_q = self._account_failures.setdefault(norm_email, deque())
        self._prune(acct_q, now)
        acct_q.append(now)
        if len(acct_q) >= self.max_attempts:
            self._locked_until[f"acct:{norm_email}"] = now + self.lockout_seconds
            acct_q.clear()

        ip_q = self._ip_failures.setdefault(norm_ip, deque())
        self._prune(ip_q, now)
        ip_q.append(now)
        if len(ip_q) >= self.ip_max_attempts:
            self._locked_until[f"ip:{norm_ip}"] = now + self.lockout_seconds
            ip_q.clear()

    def record_success(self, *, email: str, client_ip: str = "unknown") -> None:
        norm_email = email.strip().lower()
        self._account_failures.pop(norm_email, None)
        self._locked_until.pop(f"acct:{norm_email}", None)
        _ = client_ip

    def reset(self) -> None:
        self._account_failures.clear()
        self._ip_failures.clear()
        self._locked_until.clear()

    # --- PostgreSQL Multi-Worker Persistence Helpers ---
    async def check_allowed_async(self, *, email: str, client_ip: str = "unknown") -> None:
        if self._sf is None:
            self.check_allowed(email=email, client_ip=client_ip)
            return
        now = datetime.now(UTC)
        keys = [f"acct:{email.strip().lower()}", f"ip:{(client_ip or 'unknown').strip() or 'unknown'}"]
        async with unscoped_transaction(self._sf) as session:
            rows = (
                await session.execute(select(LoginAttemptBucket).where(LoginAttemptBucket.bucket_key.in_(keys)))
            ).scalars().all()
            for row in rows:
                if row.locked_until is not None and row.locked_until > now:
                    retry_after = max(1, int(math.ceil((row.locked_until - now).total_seconds())))
                    raise AppError("auth.rate_limited", status_code=429, params={"retry_after": retry_after})

    async def _increment_pg_bucket(self, session: AsyncSession, key: str, limit: int, now: datetime) -> None:
        row = (
            await session.execute(select(LoginAttemptBucket).where(LoginAttemptBucket.bucket_key == key))
        ).scalar_one_or_none()
        cutoff = now - timedelta(seconds=self.window_seconds)
        if row is None:
            row = LoginAttemptBucket(
                bucket_key=key,
                fail_count=1,
                window_started_at=now,
                locked_until=(now + timedelta(seconds=self.lockout_seconds)) if limit <= 1 else None,
                updated_at=now,
            )
            session.add(row)
            return
        if row.window_started_at < cutoff:
            row.fail_count = 1
            row.window_started_at = now
            row.locked_until = None
        else:
            row.fail_count += 1
        if row.fail_count >= limit:
            row.locked_until = now + timedelta(seconds=self.lockout_seconds)
            row.fail_count = 0
        row.updated_at = now

    async def record_failure_async(self, *, email: str, client_ip: str = "unknown") -> None:
        if self._sf is None:
            self.record_failure(email=email, client_ip=client_ip)
            return
        now = datetime.now(UTC)
        norm_email = email.strip().lower()
        norm_ip = (client_ip or "unknown").strip() or "unknown"
        async with unscoped_transaction(self._sf) as session:
            await self._increment_pg_bucket(session, f"acct:{norm_email}", self.max_attempts, now)
            await self._increment_pg_bucket(session, f"ip:{norm_ip}", self.ip_max_attempts, now)

    async def record_success_async(self, *, email: str, client_ip: str = "unknown") -> None:
        if self._sf is None:
            self.record_success(email=email, client_ip=client_ip)
            return
        key = f"acct:{email.strip().lower()}"
        async with unscoped_transaction(self._sf) as session:
            await session.execute(delete(LoginAttemptBucket).where(LoginAttemptBucket.bucket_key == key))
