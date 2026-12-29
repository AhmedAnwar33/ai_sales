from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from babel import dates as babel_dates
from babel import numbers as babel_numbers
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import NullTranslations, Translations

from framework.i18n.context import SUPPORTED_LOCALES, current_locale_var, get_text_direction

DEFAULT_LOCALES_DIR = Path(__file__).resolve().parent / "locales"


def compile_po_to_mo(locales_dir: Path = DEFAULT_LOCALES_DIR, domain: str = "messages") -> int:
    """Compile all .po message catalogs under locales_dir into binary .mo catalogs via Babel."""
    compiled = 0
    if not locales_dir.exists():
        return 0
    for po_path in sorted(locales_dir.glob(f"*/LC_MESSAGES/{domain}.po")):
        mo_path = po_path.with_suffix(".mo")
        with po_path.open("rb") as po_file:
            catalog = read_po(po_file, locale=po_path.parents[1].name)
        with mo_path.open("wb") as mo_file:
            write_mo(mo_file, catalog)
        compiled += 1
    return compiled


def parse_accept_language(header_value: str | None, supported: tuple[str, ...] = SUPPORTED_LOCALES) -> str | None:
    """Parse HTTP Accept-Language header and return the highest-priority supported locale."""
    if not header_value:
        return None
    candidates: list[tuple[float, str]] = []
    for raw_part in header_value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        pieces = part.split(";")
        lang = pieces[0].strip().lower().split("-", 1)[0].split("_", 1)[0]
        q = 1.0
        for param in pieces[1:]:
            param = param.strip()
            if param.startswith("q="):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        if lang in supported:
            candidates.append((q, lang))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


class I18nService:
    """Babel-powered multi-locale i18n service supporting RTL/LTR and modular catalog merging."""

    def __init__(
        self,
        *,
        default_locale: str = "ar",
        supported_locales: tuple[str, ...] = SUPPORTED_LOCALES,
        catalog_dirs: list[Path] | None = None,
        domain: str = "messages",
    ) -> None:
        self.default_locale = default_locale
        self.supported_locales = supported_locales
        self.domain = domain
        self._catalog_dirs: list[Path] = list(catalog_dirs or [DEFAULT_LOCALES_DIR])
        self._translations: dict[str, NullTranslations] = {}
        self.reload()

    def register_catalog_dir(self, path: Path) -> None:
        if path not in self._catalog_dirs:
            self._catalog_dirs.append(path)
            self.reload()

    def reload(self) -> None:
        """Compile any missing/newer .mo catalogs and load merged Babel Translations per locale."""
        for cdir in self._catalog_dirs:
            self._ensure_compiled(cdir)
        self._translations.clear()
        for loc in self.supported_locales:
            merged: Translations | NullTranslations = NullTranslations()
            for cdir in self._catalog_dirs:
                loaded = Translations.load(dirname=str(cdir), locales=[loc], domain=self.domain)
                if isinstance(loaded, Translations):
                    if isinstance(merged, Translations):
                        merged.merge(loaded)
                    else:
                        merged = loaded
            self._translations[loc] = merged

    def _ensure_compiled(self, cdir: Path) -> None:
        if not cdir.exists():
            return
        for po_path in cdir.glob(f"*/LC_MESSAGES/{self.domain}.po"):
            mo_path = po_path.with_suffix(".mo")
            if not mo_path.exists() or po_path.stat().st_mtime > mo_path.stat().st_mtime:
                with po_path.open("rb") as po_file:
                    catalog = read_po(po_file, locale=po_path.parents[1].name)
                with mo_path.open("wb") as mo_file:
                    write_mo(mo_file, catalog)

    def normalize_locale(self, raw: str | None) -> str | None:
        if not raw:
            return None
        primary = raw.strip().lower().split("-", 1)[0].split("_", 1)[0]
        return primary if primary in self.supported_locales else None

    def resolve_locale(
        self,
        *,
        query_lang: str | None = None,
        cookie_lang: str | None = None,
        user_locale: str | None = None,
        org_locale: str | None = None,
        accept_language: str | None = None,
    ) -> str:
        """Resolve effective locale: ?lang > cookie > user > org > Accept-Language > default."""
        for candidate in (query_lang, cookie_lang, user_locale, org_locale):
            norm = self.normalize_locale(candidate)
            if norm:
                return norm
        parsed = parse_accept_language(accept_language, self.supported_locales)
        return parsed or self.default_locale

    def direction(self, locale: str | None = None) -> Literal["rtl", "ltr"]:
        active = self.normalize_locale(locale) or current_locale_var.get() or self.default_locale
        return get_text_direction(active)

    def gettext(self, message_key: str, *, locale: str | None = None, **params: Any) -> str:
        active = self.normalize_locale(locale) or current_locale_var.get() or self.default_locale
        translator = self._translations.get(active)
        translated = translator.gettext(message_key) if translator else message_key
        if params:
            try:
                return translated.format(**params)
            except (KeyError, ValueError):
                return translated
        return translated

    def format_date(self, value: date | datetime, *, locale: str | None = None, fmt: str = "medium") -> str:
        active = self.normalize_locale(locale) or current_locale_var.get() or self.default_locale
        return str(babel_dates.format_date(value, format=fmt, locale=active))

    def format_currency(
        self,
        amount: float | int | Decimal,
        currency: str = "EGP",
        *,
        locale: str | None = None,
    ) -> str:
        active = self.normalize_locale(locale) or current_locale_var.get() or self.default_locale
        return str(babel_numbers.format_currency(amount, currency, locale=active))
