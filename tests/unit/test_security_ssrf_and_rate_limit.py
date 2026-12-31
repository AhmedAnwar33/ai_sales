"""Unit tests for Stage 1 security & honesty gates: SSRF safe_fetch, LoginRateLimiter, zero PYTEST_CURRENT_TEST."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from framework.kernel.errors import AppError
from framework.security.rate_limit import LoginRateLimiter
from framework.security.ssrf import SSRFBlockedError, safe_fetch, validate_public_url
from modules.ai_sales.adapters import PoliteWebProfilerAdapter
from modules.ai_sales.providers import import_icp_from_website


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "file:///etc/passwd",
        "ftp://example.com/data",
        "http://user:pass@example.com/",
        "http://localhost:8090/health",
        "http://api.localhost/secret",
        "http://internal.local/admin",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://127.0.0.1:5432/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://172.16.0.10/",
        "http://192.168.1.1/",
        "http://[::1]:8090/",
        "http://[::ffff:169.254.169.254]/",
        "http://0.0.0.0/",
    ],
)
def test_validate_public_url_blocks_ssrf_targets(bad_url: str) -> None:
    with pytest.raises(SSRFBlockedError):
        validate_public_url(bad_url, skip_dns_resolution=True)


@pytest.mark.unit
def test_validate_public_url_blocks_dns_rebinding_to_private_or_metadata_ip() -> None:
    with pytest.raises(SSRFBlockedError, match="security.ssrf_blocked"):
        validate_public_url(
            "https://evil-rebind.example.com/path",
            resolve_fn=lambda _host: ["169.254.169.254"],
        )

    with pytest.raises(SSRFBlockedError):
        validate_public_url(
            "https://mixed-dns.example.com/",
            resolve_fn=lambda _host: ["93.184.216.34", "127.0.0.1"],
        )

    ok_url = validate_public_url(
        "https://public.example.com/about",
        resolve_fn=lambda _host: ["93.184.216.34"],
    )
    assert ok_url == "https://public.example.com/about"


@pytest.mark.unit
async def test_safe_fetch_blocks_redirect_ssrf_and_allows_public_redirect() -> None:
    def _redirect_to_metadata(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/computeMetadata/v1/"})
        return httpx.Response(200, text="SHOULD_NEVER_REACH")

    with pytest.raises(SSRFBlockedError):
        await safe_fetch(
            "https://public.example.com/start",
            transport=httpx.MockTransport(_redirect_to_metadata),
            resolve_fn=lambda _h: ["93.184.216.34"],
        )

    def _public_redirect(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://public.example.com/new"})
        return httpx.Response(200, text="OK_PUBLIC")

    resp = await safe_fetch(
        "https://public.example.com/old",
        transport=httpx.MockTransport(_public_redirect),
        resolve_fn=lambda _h: ["93.184.216.34"],
    )
    assert resp.status_code == 200
    assert resp.text == "OK_PUBLIC"


@pytest.mark.unit
async def test_import_icp_and_web_profiler_enforce_ssrf_guard() -> None:
    res = await import_icp_from_website("http://169.254.169.254/computeMetadata/v1/")
    assert res["ok"] is False
    assert res["error"] == "ssrf_blocked"

    profiler = PoliteWebProfilerAdapter()
    with pytest.raises(SSRFBlockedError):
        await profiler.profile_company("http://127.0.0.1:8090/health")


@pytest.mark.unit
def test_login_rate_limiter_locks_and_recovers() -> None:
    now = [1000.0]
    limiter = LoginRateLimiter(max_attempts=3, lockout_seconds=60, ip_max_attempts=10, clock=lambda: now[0])

    for _ in range(3):
        limiter.check_allowed(email="user@demo.eg", client_ip="1.2.3.4")
        limiter.record_failure(email="user@demo.eg", client_ip="1.2.3.4")

    with pytest.raises(AppError) as exc_info:
        limiter.check_allowed(email="user@demo.eg", client_ip="1.2.3.4")
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == "auth.rate_limited"
    assert int(exc_info.value.params["retry_after"]) >= 59

    # Different email on same IP is still allowed until IP threshold is hit
    limiter.check_allowed(email="other@demo.eg", client_ip="1.2.3.4")

    # After lockout expires, account is unlocked and success clears counter
    now[0] += 61.0
    limiter.check_allowed(email="user@demo.eg", client_ip="1.2.3.4")
    limiter.record_success(email="user@demo.eg", client_ip="1.2.3.4")
    limiter.check_allowed(email="user@demo.eg", client_ip="1.2.3.4")


@pytest.mark.unit
def test_zero_pytest_current_test_branches_in_production_code() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    hits: list[str] = []
    for folder in ("framework", "modules", "cli"):
        for py_file in (repo_root / folder).rglob("*.py"):
            text = py_file.read_text(encoding="utf-8")
            if "PYTEST_CURRENT_TEST" in text:
                hits.append(str(py_file.relative_to(repo_root)))
    assert hits == [], f"Production files must not branch on PYTEST_CURRENT_TEST: {hits}"
