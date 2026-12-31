from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from framework.i18n.catalogs import I18nService
from framework.kernel.errors import AppError

ErrorKind = Literal["validation_error", "user_error", "server_error"]


def _resolve_locale(request: Request) -> str:
    return str(getattr(request.state, "locale", "ar") or "ar")


def _get_i18n(request: Request) -> I18nService | None:
    svc = getattr(request.app.state, "i18n", None)
    return svc if isinstance(svc, I18nService) else None


def _translate(
    request: Request,
    msg_key: str,
    fallback: str,
    params: dict[str, Any] | None = None,
) -> str:
    i18n = _get_i18n(request)
    if i18n is None:
        return fallback
    translated = i18n.gettext(msg_key, locale=_resolve_locale(request), **(params or {}))
    return fallback if translated == msg_key else translated


def build_error_wizard_payload(
    request: Request,
    *,
    kind: ErrorKind,
    status_code: int,
    code: str,
    message: str | None = None,
    fields: list[dict[str, str]] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    title_keys = {
        "validation_error": ("error.validation_title", "Validation Error"),
        "user_error": ("error.user_title", "User Error"),
        "server_error": ("error.server_title", "Unexpected Server Error"),
    }
    t_key, t_fallback = title_keys[kind]
    title = _translate(request, t_key, t_fallback)
    resolved_msg = message or _translate(request, code, code, params=params)
    return {
        "kind": kind,
        "status_code": status_code,
        "title": title,
        "code": code,
        "detail": code,
        "message": resolved_msg,
        "fields": fields or [],
        "params": params or {},
    }


def make_app_error_response(request: Request, exc: AppError) -> JSONResponse:
    raw_fields = exc.params.get("fields") if isinstance(exc.params, dict) else None
    fields: list[dict[str, str]] = raw_fields if isinstance(raw_fields, list) else []
    kind: ErrorKind = (
        "validation_error"
        if exc.status_code == 422 or bool(fields)
        else ("server_error" if exc.status_code >= 500 else "user_error")
    )
    payload = build_error_wizard_payload(
        request,
        kind=kind,
        status_code=exc.status_code,
        code=exc.code,
        message=str(exc.params.get("message")) if exc.params.get("message") else None,
        fields=fields,
        params=exc.params,
    )
    headers: dict[str, str] = {}
    if exc.status_code == 429 and isinstance(exc.params, dict) and exc.params.get("retry_after") is not None:
        headers["Retry-After"] = str(exc.params["retry_after"])
    if request.headers.get("HX-Request", "").lower() == "true":
        headers["HX-Trigger"] = json.dumps({"aifw:error-wizard": payload}, ensure_ascii=True)
        headers["HX-Reswap"] = "none"
    return JSONResponse(status_code=exc.status_code, content=payload, headers=headers)


def make_validation_error_response(request: Request, exc: RequestValidationError) -> JSONResponse:
    fields: list[dict[str, str]] = []
    for err in exc.errors():
        loc_parts = [str(p) for p in err.get("loc", ()) if str(p) not in {"body", "query", "path"}]
        field_name = ".".join(loc_parts) or "input"
        fields.append({"field": field_name, "message": str(err.get("msg") or "Invalid value")})

    payload = build_error_wizard_payload(
        request,
        kind="validation_error",
        status_code=422,
        code="validation.failed",
        message=_translate(
            request,
            "error.validation_subtitle",
            "Please review and correct the highlighted fields below.",
        ),
        fields=fields,
    )
    headers: dict[str, str] = {}
    if request.headers.get("HX-Request", "").lower() == "true":
        headers["HX-Trigger"] = json.dumps({"aifw:error-wizard": payload}, ensure_ascii=True)
        headers["HX-Reswap"] = "none"
    return JSONResponse(status_code=422, content=payload, headers=headers)


def make_unhandled_error_response(request: Request, exc: Exception) -> JSONResponse:
    is_strict = getattr(request.app.state.settings, "is_strict_env", False)
    msg = (
        _translate(request, "error.server_generic", "An unexpected error occurred. Please try again.")
        if is_strict
        else f"{type(exc).__name__}: {exc}"
    )
    payload = build_error_wizard_payload(
        request,
        kind="server_error",
        status_code=500,
        code="server.internal_error",
        message=msg,
    )
    headers: dict[str, str] = {}
    if request.headers.get("HX-Request", "").lower() == "true":
        headers["HX-Trigger"] = json.dumps({"aifw:error-wizard": payload}, ensure_ascii=True)
        headers["HX-Reswap"] = "none"
    return JSONResponse(status_code=500, content=payload, headers=headers)
