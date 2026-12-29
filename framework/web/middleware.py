from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from framework.i18n.catalogs import I18nService
from framework.i18n.context import current_locale_var

LANG_COOKIE_NAME = "aifw_lang"


def _append_vary_tokens(response: Response, tokens: tuple[str, ...]) -> None:
    existing = response.headers.get("Vary", "")
    current = [part.strip() for part in existing.split(",") if part.strip()]
    lower_set = {part.lower() for part in current}
    for token in tokens:
        if token.lower() not in lower_set:
            current.append(token)
            lower_set.add(token.lower())
    if current:
        response.headers["Vary"] = ", ".join(current)


class LocaleMiddleware(BaseHTTPMiddleware):
    """Resolve request locale (?lang > cookie > Accept-Language > default) and set Vary headers."""

    def __init__(self, app, i18n: I18nService) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.i18n = i18n

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        query_lang = request.query_params.get("lang")
        cookie_lang = request.cookies.get(LANG_COOKIE_NAME)
        accept_lang = request.headers.get("Accept-Language")

        locale = self.i18n.resolve_locale(
            query_lang=query_lang,
            cookie_lang=cookie_lang,
            accept_language=accept_lang,
        )
        direction = self.i18n.direction(locale)
        request.state.locale = locale
        request.state.dir = direction

        token = current_locale_var.set(locale)
        try:
            response = await call_next(request)
        finally:
            current_locale_var.reset(token)

        if query_lang and self.i18n.normalize_locale(query_lang):
            response.set_cookie(
                key=LANG_COOKIE_NAME,
                value=locale,
                httponly=False,
                samesite="lax",
                path="/",
                max_age=365 * 24 * 3600,
            )

        if request.url.path.startswith("/app"):
            _append_vary_tokens(response, ("HX-Request", "Accept-Language"))
        else:
            _append_vary_tokens(response, ("Accept-Language",))
        return response
