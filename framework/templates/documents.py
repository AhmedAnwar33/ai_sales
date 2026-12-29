from __future__ import annotations

import asyncio
from typing import Any

from framework.kernel.errors import AppError
from framework.templates.engine import TemplateEngine


class DocumentService:
    """
    RTL-ready PDF & Transactional Email Generator powered by TemplateEngine + WeasyPrint.
    """

    def __init__(self, templates: TemplateEngine) -> None:
        self._templates = templates

    def render_html(self, template_name: str, context: dict[str, Any]) -> str:
        return self._templates.render_ui(template_name, context)

    def render_email(
        self,
        template_name: str,
        *,
        subject: str,
        context: dict[str, Any],
    ) -> dict[str, str]:
        loc = str(context.get("locale") or self._templates.i18n.default_locale)
        direction = self._templates.i18n.direction(loc)
        html = self._templates.render_ui(template_name, {"subject": subject, "dir": direction, **context})
        return {"subject": subject, "html": html}

    async def render_pdf(self, template_name: str, context: dict[str, Any]) -> bytes:
        loc = str(context.get("locale") or self._templates.i18n.default_locale)
        direction = self._templates.i18n.direction(loc)
        html = self._templates.render_ui(template_name, {"dir": direction, **context})
        try:
            from weasyprint import HTML  # type: ignore[import-untyped]
        except ImportError as exc:
            raise AppError("documents.weasyprint_not_installed", status_code=503) from exc

        def _compile() -> bytes:
            pdf_bytes: bytes = HTML(string=html).write_pdf()
            return pdf_bytes

        return await asyncio.to_thread(_compile)
