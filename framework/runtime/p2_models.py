from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped

from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin


class SequenceCounter(CoreBase, TenantMixin):
    """Per-tenant atomic sequence generator (e.g. `CNT/2026/0001`, `INV/2026/0042`)."""

    __tablename__ = "core_sequences"
    __table_args__ = (UniqueConstraint("org_id", "code", name="uq_core_sequences_org_code"),)

    id: Mapped[UUID] = fields.Id()
    code: Mapped[str] = fields.Char(64, index=True, required=True, default=None)
    name: Mapped[str] = fields.Char(160, default="")
    prefix: Mapped[str] = fields.Char(32, default="REC/")
    suffix: Mapped[str] = fields.Char(32, default="")
    padding: Mapped[int] = fields.Integer(default=4)
    next_number: Mapped[int] = fields.Integer(default=1)
    step: Mapped[int] = fields.Integer(default=1)
    use_year: Mapped[bool] = fields.Boolean(default=True)


class SavedFilter(CoreBase, TenantMixin):
    """Saved favorite search / filter / group-by preset scoped per tenant & optional user."""

    __tablename__ = "core_saved_filters"

    id: Mapped[UUID] = fields.Id()
    action_id: Mapped[str] = fields.Char(120, index=True, required=True, default=None)
    name: Mapped[str] = fields.Char(160, required=True, default=None)
    user_id: Mapped[UUID | None] = fields.Many2one("users", required=False, ondelete="CASCADE")
    is_shared: Mapped[bool] = fields.Boolean(default=False)
    is_default: Mapped[bool] = fields.Boolean(default=False)
    query_params_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
