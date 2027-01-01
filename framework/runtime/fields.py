from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean as SA_Boolean
from sqlalchemy import Date as SA_Date
from sqlalchemy import DateTime as SA_DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Integer as SA_Integer
from sqlalchemy import LargeBinary as SA_LargeBinary
from sqlalchemy import Numeric as SA_Numeric
from sqlalchemy import String as SA_String
from sqlalchemy import Text as SA_Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

_SCRIPT_TAG_RE = re.compile(r"<\s*(script|iframe|object|embed)[^>]*>.*?<\s*/\s*\1\s*>", re.I | re.S)
_EVENT_ATTR_RE = re.compile(r"\s+on[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_JS_HREF_RE = re.compile(r"(href|src)\s*=\s*([\"'])\s*javascript:[^\"']*\2", re.I)


def sanitize_html_fragment(raw_html: str) -> str:
    """Strip executable tags, inline event handlers, and javascript: URIs from HTML fields."""
    cleaned = _SCRIPT_TAG_RE.sub("", raw_html or "")
    cleaned = _EVENT_ATTR_RE.sub("", cleaned)
    cleaned = _JS_HREF_RE.sub(r'\1="#"', cleaned)
    return cleaned.strip()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def Id() -> Any:
    """Primary UUID identifier column (Odoo-style shorthand)."""
    return mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)


def Char(
    max_length: int = 160,
    *,
    required: bool = False,
    default: str | None = "",
    unique: bool = False,
    index: bool = False,
) -> Any:
    """Odoo-style `fields.Char` mapped directly to SQLAlchemy `String(max_length)`."""
    kwargs: dict[str, Any] = {
        "nullable": not required and default is None,
        "unique": unique,
        "index": index,
    }
    if default is not None:
        kwargs["default"] = default
    return mapped_column(SA_String(max_length), **kwargs)


def Text(*, required: bool = False, default: str | None = "") -> Any:
    """Odoo-style `fields.Text` mapped directly to SQLAlchemy `Text`."""
    kwargs: dict[str, Any] = {"nullable": not required and default is None}
    if default is not None:
        kwargs["default"] = default
    return mapped_column(SA_Text, **kwargs)


def Integer(*, required: bool = True, default: int | None = 0, index: bool = False) -> Any:
    """Odoo-style `fields.Integer` mapped directly to SQLAlchemy `Integer`."""
    kwargs: dict[str, Any] = {"nullable": not required, "index": index}
    if default is not None:
        kwargs["default"] = default
    return mapped_column(SA_Integer, **kwargs)


def Monetary(
    *,
    precision: int = 12,
    scale: int = 2,
    required: bool = True,
    default: Decimal | None = Decimal("0.00"),
) -> Any:
    """Odoo-style `fields.Monetary` mapped directly to SQLAlchemy `Numeric(precision, scale)`."""
    kwargs: dict[str, Any] = {"nullable": not required}
    if default is not None:
        kwargs["default"] = default
    return mapped_column(SA_Numeric(precision, scale), **kwargs)


def Boolean(*, default: bool = False, required: bool = True) -> Any:
    """Odoo-style `fields.Boolean` mapped directly to SQLAlchemy `Boolean`."""
    return mapped_column(SA_Boolean, nullable=not required, default=default)


def Datetime(*, required: bool = False, default_now: bool = False, onupdate_now: bool = False) -> Any:
    """Odoo-style `fields.Datetime` mapped directly to timezone-aware `DateTime(timezone=True)`."""
    kwargs: dict[str, Any] = {"nullable": not required}
    if default_now:
        kwargs["default"] = _utc_now
    if onupdate_now:
        kwargs["onupdate"] = _utc_now
    return mapped_column(SA_DateTime(timezone=True), **kwargs)


def Date(*, required: bool = False, default_today: bool = False) -> Any:
    """Odoo-style `fields.Date` mapped directly to SQLAlchemy `Date`."""
    kwargs: dict[str, Any] = {"nullable": not required}
    if default_today:
        kwargs["default"] = date.today
    return mapped_column(SA_Date, **kwargs)


def Binary(*, required: bool = False) -> Any:
    """Odoo-style `fields.Binary` mapped to SQLAlchemy `LargeBinary`."""
    return mapped_column(SA_LargeBinary, nullable=not required)


def Image(*, required: bool = False) -> Any:
    """Odoo-style `fields.Image` binary attachment column."""
    return Binary(required=required)


def Html(*, required: bool = False, default: str | None = "") -> Any:
    """Odoo-style `fields.Html` rich-text column (pair with `sanitize_html_fragment` on write)."""
    return Text(required=required, default=default)


class ActiveMixin:
    """Odoo-style soft-archive mixin (`active = True` by default)."""

    active: Mapped[bool] = Boolean(default=True, required=True)


def Selection(
    choices: list[tuple[str, str]] | tuple[str, ...],
    *,
    default: str | None = None,
    max_length: int = 64,
    required: bool = True,
    index: bool = False,
) -> Any:
    """Odoo-style `fields.Selection` mapped directly to SQLAlchemy `String(max_length)`."""
    first_val = choices[0][0] if choices and isinstance(choices[0], tuple) else (choices[0] if choices else "")
    return mapped_column(
        SA_String(max_length),
        nullable=not required,
        default=default if default is not None else first_val,
        index=index,
    )


def Json(*, default_factory: Callable[[], Any] = dict, required: bool = True) -> Any:
    """Odoo-style JSONB field (`fields.Json`) for structured metadata/settings."""
    return mapped_column(JSONB, nullable=not required, default=default_factory)


def Many2one(
    comodel_target: str,
    *,
    required: bool = False,
    ondelete: str = "SET NULL",
    index: bool = True,
) -> Any:
    """
    Odoo-style `fields.Many2one` foreign-key UUID column.
    Accepts either `'organizations'` (auto-resolves to `'organizations.id'`) or `'organizations.id'`.
    """
    fk_target = comodel_target if "." in comodel_target else f"{comodel_target}.id"
    return mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(fk_target, ondelete=ondelete),
        nullable=not required,
        index=index,
    )


def One2many(
    comodel_name: str,
    *,
    back_populates: str | None = None,
    foreign_keys: Any | None = None,
    cascade: str = "all, delete-orphan",
    lazy: str = "selectin",
) -> Any:
    """Odoo-style `fields.One2many` mapped cleanly to SQLAlchemy 2.0 `relationship()`."""
    kwargs: dict[str, Any] = {"cascade": cascade, "lazy": lazy}
    if back_populates is not None:
        kwargs["back_populates"] = back_populates
    if foreign_keys is not None:
        kwargs["foreign_keys"] = foreign_keys
    return relationship(comodel_name, **kwargs)


def Many2many(
    comodel_name: str,
    *,
    secondary: Any,
    back_populates: str | None = None,
    primaryjoin: Any | None = None,
    secondaryjoin: Any | None = None,
    viewonly: bool = False,
    overlaps: str | None = None,
    lazy: str = "selectin",
) -> Any:
    """Odoo-style `fields.Many2many` mapped cleanly to SQLAlchemy 2.0 `relationship(secondary=...)`."""
    kwargs: dict[str, Any] = {"secondary": secondary, "lazy": lazy, "viewonly": viewonly}
    if back_populates is not None:
        kwargs["back_populates"] = back_populates
    if primaryjoin is not None:
        kwargs["primaryjoin"] = primaryjoin
    if secondaryjoin is not None:
        kwargs["secondaryjoin"] = secondaryjoin
    if overlaps is not None:
        kwargs["overlaps"] = overlaps
    return relationship(comodel_name, **kwargs)


def Many2oneRel(
    comodel_name: str,
    *,
    foreign_keys: Any | None = None,
    back_populates: str | None = None,
    lazy: str = "selectin",
) -> Any:
    """Companion ORM relationship object for a `fields.Many2one` FK column (used by Starlette-Admin & ORM)."""
    kwargs: dict[str, Any] = {"lazy": lazy}
    if foreign_keys is not None:
        kwargs["foreign_keys"] = foreign_keys
    if back_populates is not None:
        kwargs["back_populates"] = back_populates
    return relationship(comodel_name, **kwargs)


__all__ = [
    "UUID",
    "ActiveMixin",
    "Binary",
    "Boolean",
    "Char",
    "Date",
    "Datetime",
    "Html",
    "Id",
    "Image",
    "Integer",
    "Json",
    "Many2many",
    "Many2one",
    "Many2oneRel",
    "Monetary",
    "One2many",
    "Selection",
    "Text",
    "sanitize_html_fragment",
]
