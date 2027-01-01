from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import parse_qs

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from framework.kernel.errors import AppError
from framework.web.auth_deps import ACCESS_COOKIE_NAME
from framework.web.error_wizard import make_app_error_response

CSRF_COOKIE_NAME = "aifw_csrftoken"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FORM_FIELD = "csrf_token"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def _is_csrf_exempt(request: Request) -> bool:
    path = request.url.path
    if path.startswith("/api/") or path.startswith("/admin") or path.startswith("/static/") or path.startswith("/public/"):
        return True
    # Stateless Bearer / API Key callers are immune to cookie-based CSRF
    if request.headers.get("Authorization") or request.headers.get("X-API-Key"):
        return True
    # Only enforce on cookie-authenticated browser sessions
    if not request.cookies.get(ACCESS_COOKIE_NAME):
        return True
    return False


async def _extract_submitted_csrf(request: Request) -> str:
    header_tok = (request.headers.get(CSRF_HEADER_NAME) or "").strip()
    if header_tok:
        return header_tok
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in content_type:
        body = await request.body()
        parsed = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        vals = parsed.get(CSRF_FORM_FIELD) or []
        return vals[0].strip() if vals else ""
    if "multipart/form-data" in content_type:
        form = await request.form()
        return str(form.get(CSRF_FORM_FIELD) or "").strip()
    return ""


class CSRFMiddleware(BaseHTTPMiddleware):
    """
    Double-Submit Cookie CSRF protection for cookie-authenticated Web/HTMX mutations.

    - Safe requests receive an `aifw_csrftoken` cookie (`SameSite=Lax`).
    - Cookie-authenticated POST/PUT/PATCH/DELETE requests under `/app/*`, `/switch-org`,
      and `/auth/logout` must present a matching `X-CSRF-Token` header or `csrf_token` field.
    - Stateless Bearer / API Key `/api/v1/*` and Starlette-Admin `/admin/*` are unaffected.
    """

    def __init__(self, app: Any, *, enabled: bool = True) -> None:
        super().__init__(app)
        self._enabled = enabled

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        existing_cookie = (request.cookies.get(CSRF_COOKIE_NAME) or "").strip()
        token_to_set: str | None = None
        if not existing_cookie:
            token_to_set = secrets.token_urlsafe(32)

        if self._enabled and request.method.upper() not in _SAFE_METHODS and not _is_csrf_exempt(request):
            submitted = await _extract_submitted_csrf(request)
            if not existing_cookie or not submitted or not secrets.compare_digest(existing_cookie, submitted):
                err = AppError("auth.csrf_invalid", status_code=403)
                return make_app_error_response(request, err)

        response = await call_next(request)
        if token_to_set is not None:
            is_secure = bool(getattr(getattr(request.app.state, "settings", None), "is_strict_env", False))
            response.set_cookie(
                key=CSRF_COOKIE_NAME,
                value=token_to_set,
                httponly=False,
                secure=is_secure,
                samesite="lax",
                path="/",
                max_age=7 * 24 * 3600,
            )
        return response
