"""In-memory sliding-window login rate limiter and temporary brute-force lockout."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

from framework.kernel.errors import AppError


class LoginRateLimiter:
    """
    Tracks failed authentication attempts per account (email) and per client IP.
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
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(1, int(lockout_seconds))
        self.ip_max_attempts = max(self.max_attempts, int(ip_max_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock or time.monotonic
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
