from __future__ import annotations

from contextvars import ContextVar
from typing import Literal

current_locale_var: ContextVar[str] = ContextVar("current_locale", default="ar")

SUPPORTED_LOCALES: tuple[str, ...] = ("ar", "en")
RTL_LOCALES: frozenset[str] = frozenset({"ar", "he", "fa", "ur"})


def get_text_direction(locale: str) -> Literal["rtl", "ltr"]:
    primary = (locale or "ar").split("-", 1)[0].split("_", 1)[0].lower()
    return "rtl" if primary in RTL_LOCALES else "ltr"
