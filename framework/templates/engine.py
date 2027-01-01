from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, select_autoescape

from framework.i18n.catalogs import I18nService
from framework.i18n.context import current_locale_var
from framework.kernel.manifest import ActionRegistry
from framework.kernel.views import WidgetRegistry, evaluate_field_condition, resolve_field_state

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CORE_UI_TEMPLATES = Path(__file__).resolve().parent / "ui"
_CORE_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


class TemplateEngine:
    """
    Unified Jinja2 engine with strict separation between:
    - UI / HTML email templates (autoescape=True, theme override -> core -> module)
    - AI Prompt / plain-text templates (autoescape=False, strict rendering)
    """

    def __init__(
        self,
        *,
        i18n: I18nService,
        action_registry: ActionRegistry | None = None,
        widget_registry: WidgetRegistry | None = None,
        theme_name: str = "tabler_rtl",
        themes_root: Path | None = None,
        static_dir: Path | None = None,
    ) -> None:
        self.i18n = i18n
        self.action_registry = action_registry
        self.widget_registry = widget_registry or WidgetRegistry()
        self.theme_name = theme_name
        self.themes_root = themes_root or (_REPO_ROOT / "themes")
        self.static_dir = (static_dir or (self.themes_root / theme_name / "static")).resolve()
        self._asset_hash_cache: dict[str, tuple[int, int, str]] = {}
        self._ui_paths: list[Path] = []
        self._prompt_paths: list[Path] = []

        theme_tpl_dir = self.themes_root / theme_name / "templates"
        if theme_tpl_dir.exists():
            self._ui_paths.append(theme_tpl_dir)
        if _CORE_UI_TEMPLATES.exists():
            self._ui_paths.append(_CORE_UI_TEMPLATES)
        if _CORE_PROMPTS_DIR.exists():
            self._prompt_paths.append(_CORE_PROMPTS_DIR)

        self.ui_env = self._build_ui_env()
        self.text_env = self._build_text_env()

    def _build_ui_env(self) -> Environment:
        loaders = [FileSystemLoader(str(p)) for p in self._ui_paths if p.exists()]
        env = Environment(
            loader=ChoiceLoader(loaders),
            autoescape=select_autoescape(["html", "xml", "j2"]),
            enable_async=False,
        )
        self._register_globals(env)
        return env

    def _build_text_env(self) -> Environment:
        loaders = [FileSystemLoader(str(p)) for p in self._prompt_paths if p.exists()]
        env = Environment(
            loader=ChoiceLoader(loaders),
            autoescape=False,
            enable_async=False,
        )
        self._register_globals(env)
        return env

    def _register_globals(self, env: Environment) -> None:
        def _t(key: str, **params: Any) -> str:
            return self.i18n.gettext(key, locale=current_locale_var.get(), **params)

        def _action_url(
            action_id: str,
            record_id: str | int | None = None,
            create: bool = False,
            **query: Any,
        ) -> str:
            if not self.action_registry:
                return "/app"
            clean_query: dict[str, str | int] = {k: str(v) for k, v in query.items() if v not in (None, "")}
            return self.action_registry.url_for(
                action_id,
                record_id=record_id,
                create=create,
                query=clean_query or None,
            )

        def _widget_template(widget_name: str) -> str:
            return self.widget_registry.resolve_template(widget_name)

        def _bilingual(ar_text: str, en_text: str = "") -> str:
            loc = current_locale_var.get()
            if loc == "en" and en_text:
                return en_text
            return ar_text or en_text

        env.globals["_"] = _t
        env.globals["t"] = _t
        env.globals["action_url"] = _action_url
        env.globals["asset_url"] = self.asset_url
        env.globals["widget_template"] = _widget_template
        env.globals["tr_label"] = _bilingual
        env.globals["resolve_field_state"] = resolve_field_state
        env.globals["evaluate_field_condition"] = evaluate_field_condition
        env.filters["format_date"] = lambda val, fmt="medium": self.i18n.format_date(val, fmt=fmt)
        env.filters["format_currency"] = lambda val, cur="EGP": self.i18n.format_currency(val, cur)

    def asset_url(self, asset_path: str) -> str:
        """Return `/static/<path>?v=<sha256[:10]>` with automatic mtime-validated content hashing."""
        clean = (asset_path or "").strip().lstrip("/")
        if clean.startswith("static/"):
            clean = clean[len("static/") :]
        if not clean:
            return "/static/"
        try:
            candidate = (self.static_dir / clean).resolve()
            candidate.relative_to(self.static_dir)
            st = candidate.stat()
            if not candidate.is_file():
                return f"/static/{clean}"
        except (OSError, ValueError):
            return f"/static/{clean}"

        cached = self._asset_hash_cache.get(clean)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            digest = cached[2]
        else:
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()[:10]
            self._asset_hash_cache[clean] = (st.st_mtime_ns, st.st_size, digest)
        return f"/static/{clean}?v={digest}"

    def add_ui_search_path(self, path: Path) -> None:
        """Append a business module's UI template directory (theme overrides remain higher priority)."""
        if path.exists() and path not in self._ui_paths:
            self._ui_paths.append(path)
            self.ui_env = self._build_ui_env()

    def add_prompt_search_path(self, path: Path) -> None:
        """Append a business module's AI prompt template directory."""
        if path.exists() and path not in self._prompt_paths:
            self._prompt_paths.append(path)
            self.text_env = self._build_text_env()

    def render_ui(self, template_name: str, context: dict[str, Any] | None = None) -> str:
        tpl = self.ui_env.get_template(template_name)
        return str(tpl.render(**(context or {})))

    def render_prompt(self, template_name: str, context: dict[str, Any] | None = None) -> str:
        tpl = self.text_env.get_template(template_name)
        return str(tpl.render(**(context or {})))
