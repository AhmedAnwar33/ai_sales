from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Mapped

from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin


class ChatterMessage(CoreBase, TenantMixin):
    """Unified Chatter & Field-Tracking timeline attached to any `(model_name, record_id)`."""

    __tablename__ = "core_chatter_messages"

    id: Mapped[UUID] = fields.Id()
    model_name: Mapped[str] = fields.Char(120, index=True, required=True, default=None)
    record_id: Mapped[str] = fields.Char(64, index=True, required=True, default=None)
    message_type: Mapped[str] = fields.Selection(
        ("comment", "tracking", "ai_note", "system"),
        default="comment",
    )
    author_id: Mapped[UUID | None] = fields.Many2one("users", required=False, ondelete="SET NULL")
    author_name: Mapped[str] = fields.Char(160, default="System")
    body: Mapped[str] = fields.Text(default="")
    changes_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)


class AutomationRule(CoreBase, TenantMixin):
    """Event-driven automation rule binding DomainEvents -> LangGraph Agent / Webhook / Chatter."""

    __tablename__ = "core_automation_rules"

    id: Mapped[UUID] = fields.Id()
    name: Mapped[str] = fields.Char(180, required=True, default=None)
    description: Mapped[str] = fields.Text(default="")
    is_active: Mapped[bool] = fields.Boolean(default=True)
    trigger_event: Mapped[str] = fields.Char(120, index=True, required=True, default=None)
    condition_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    action_type: Mapped[str] = fields.Selection(
        ("run_agent", "post_chatter", "webhook", "emit_event"),
        default="run_agent",
    )
    action_config_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    priority: Mapped[int] = fields.Integer(default=10)
    run_count: Mapped[int] = fields.Integer(default=0)
    last_run_at: Mapped[datetime | None] = fields.Datetime(required=False)


class AutomationRun(CoreBase, TenantMixin):
    """Immutable telemetry log of every AutomationRule execution (latency, result, errors)."""

    __tablename__ = "core_automation_runs"

    id: Mapped[UUID] = fields.Id()
    rule_id: Mapped[UUID] = fields.Many2one("core_automation_rules", required=True, ondelete="CASCADE")
    trigger_event: Mapped[str] = fields.Char(120, required=True, default=None)
    status: Mapped[str] = fields.Selection(
        ("succeeded", "failed", "waiting_approval"),
        default="succeeded",
    )
    duration_ms: Mapped[int] = fields.Integer(default=0)
    payload_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    result_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    error_message: Mapped[str] = fields.Text(default="")


class ScheduledJob(CoreBase, TenantMixin):
    """PostgreSQL-backed durable recurring job (Interval / Cron) locked via FOR UPDATE SKIP LOCKED."""

    __tablename__ = "core_scheduled_jobs"

    id: Mapped[UUID] = fields.Id()
    name: Mapped[str] = fields.Char(180, required=True, default=None)
    description: Mapped[str] = fields.Text(default="")
    is_active: Mapped[bool] = fields.Boolean(default=True)
    schedule_type: Mapped[str] = fields.Selection(("interval", "cron"), default="interval")
    interval_seconds: Mapped[int] = fields.Integer(default=300)
    cron_expr: Mapped[str] = fields.Char(64, default="")
    action_type: Mapped[str] = fields.Selection(
        ("run_agent", "webhook", "emit_event"),
        default="run_agent",
    )
    action_config_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    next_run_at: Mapped[datetime | None] = fields.Datetime(required=False)
    last_run_at: Mapped[datetime | None] = fields.Datetime(required=False)
    last_status: Mapped[str] = fields.Char(32, default="idle")
    last_error: Mapped[str] = fields.Text(default="")
    run_count: Mapped[int] = fields.Integer(default=0)
