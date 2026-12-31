"""SSRF-safe outbound HTTP client and public URL validation guardrails."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from framework.kernel.errors import AppError

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_EXACT_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
    }
)
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")

ResolveFn = Callable[[str], list[str]]


class SSRFBlockedError(AppError):
    """Raised whenever a target URL resolves to a blocked, private, or metadata address."""

    def __init__(self, reason: str, *, url: str = "") -> None:
        super().__init__(
            "security.ssrf_blocked",
            status_code=422,
            params={"reason": reason, "url": url},
        )
        self.reason = reason


def _assert_public_ip(raw_ip: str, *, url: str) -> None:
    try:
        ip_obj = ipaddress.ip_address(raw_ip)
    except ValueError as exc:
        raise SSRFBlockedError(f"invalid_ip:{raw_ip}", url=url) from exc

    # Unpack IPv4-mapped IPv6 addresses (e.g. ::ffff:127.0.0.1 or ::ffff:169.254.169.254)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        raise SSRFBlockedError(f"non_public_ip:{ip_obj}", url=url)


def _default_resolve_host(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"dns_resolution_failed:{host}", url=host) from exc
    ips = sorted({str(info[4][0]) for info in infos if info[4]})
    if not ips:
        raise SSRFBlockedError(f"dns_no_records:{host}", url=host)
    return ips


def validate_public_url(
    url: str,
    *,
    resolve_fn: ResolveFn | None = None,
    skip_dns_resolution: bool = False,
) -> str:
    """
    Validate that ``url`` is an http(s) URL pointing strictly to a public, globally routable host.
    Blocks loopback, RFC1918 private networks, link-local / cloud metadata (169.254.169.254),
    internal hostnames, and embedded URL credentials.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise SSRFBlockedError("empty_url", url=cleaned)

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"disallowed_scheme:{parsed.scheme or 'none'}", url=cleaned)
    if parsed.username or parsed.password:
        raise SSRFBlockedError("userinfo_not_allowed", url=cleaned)

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("missing_hostname", url=cleaned)
    if host in _BLOCKED_EXACT_HOSTS or any(host.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        raise SSRFBlockedError(f"blocked_hostname:{host}", url=cleaned)

    # Check IP literals first (always enforced, even when using MockTransport in tests)
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        _assert_public_ip(host, url=cleaned)
        return cleaned

    if skip_dns_resolution and resolve_fn is None:
        return cleaned

    resolver = resolve_fn or _default_resolve_host
    resolved_ips = resolver(host)
    if not resolved_ips:
        raise SSRFBlockedError(f"dns_no_records:{host}", url=cleaned)
    for ip_str in resolved_ips:
        _assert_public_ip(ip_str, url=cleaned)
    return cleaned


async def safe_fetch(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json: Any = None,
    data: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float = 8.0,
    max_redirects: int = 5,
    transport: httpx.AsyncBaseTransport | None = None,
    resolve_fn: ResolveFn | None = None,
) -> httpx.Response:
    """
    Execute an outbound HTTP request with SSRF validation on the initial URL and EVERY redirect hop.
    """
    skip_dns = transport is not None and resolve_fn is None
    current_url = validate_public_url(url, resolve_fn=resolve_fn, skip_dns_resolution=skip_dns)
    current_method = method.upper()
    current_json = json
    current_data = data
    current_params = params

    async with httpx.AsyncClient(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
    ) as client:
        for _ in range(max_redirects + 1):
            resp = await client.request(
                current_method,
                current_url,
                headers=headers,
                json=current_json,
                data=current_data,
                params=current_params,
            )
            if resp.status_code not in _REDIRECT_STATUSES:
                return resp

            location = resp.headers.get("location", "").strip()
            if not location:
                return resp

            next_url = urljoin(current_url, location)
            current_url = validate_public_url(next_url, resolve_fn=resolve_fn, skip_dns_resolution=skip_dns)
            if resp.status_code == 303 or (resp.status_code in (301, 302) and current_method == "POST"):
                current_method = "GET"
                current_json = None
                current_data = None
            current_params = None

        raise SSRFBlockedError("too_many_redirects", url=current_url)
