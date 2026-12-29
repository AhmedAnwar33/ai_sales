from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Domain/service error carrying a translatable i18n key instead of hardcoded prose."""

    def __init__(
        self,
        code: str,
        *,
        status_code: int = 400,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.status_code = status_code
        self.params = params or {}
        super().__init__(code)
