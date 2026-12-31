from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import structlog
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.automation_models import AutomationRule, AutomationRun, ScheduledJob
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction, unscoped_transaction
from framework.security.models import Organization

logger = structlog.get_logger(__name__)

ActionHandler = Callable[
    [UUID, UUID | None, dict[str, Any], dict[str, Any], str],
    Awaitable[tuple[str, dict[str, Any]]],
]

_SYSTEM_USER_UUID = UUID("00000000-0000-0000-0000-000000000000")
_MAX_EVENT_CHAIN_DEPTH = 3


class _SafeFormatDict(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_template_str(template: str, payload: dict[str, Any]) -> str:
    if not template:
        return ""
    try:
        return template.format_map(_SafeFormatDict(payload))
    except Exception:
        return template


def _resolve_dotted(payload: dict[str, Any], dotted_key: str) -> tuple[bool, Any]:
    cur: Any = payload
    for part in dotted_key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _match_operator(actual: Any, found: bool, ops: dict[str, Any]) -> bool:
    for op_name, expected in ops.items():
        if op_name == "$in" and (not found or actual not in expected):
            return False
        if op_name == "$ne" and found and actual == expected:
            return False
        if op_name == "$exists" and found != bool(expected):
            return False
    return True


def matches_condition(payload: dict[str, Any], condition: dict[str, Any] | None) -> bool:
    """Safely evaluate declarative JSONB rule conditions (zero eval())."""
    if not condition:
        return True
    for key, expected in condition.items():
        found, actual = _resolve_dotted(payload, key)
        if isinstance(expected, dict):
            if not _match_operator(actual, found, expected):
                return False
        elif not found or actual != expected:
            return False
    return True


def _parse_cron_field(expr: str, min_v: int, max_v: int) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, step_raw = part.split("/", 1)
            step = max(1, int(step_raw))
        else:
            base = part
        if base == "*":
            start, end = min_v, max_v
        elif "-" in base:
            s_raw, e_raw = base.split("-", 1)
            start, end = int(s_raw), int(e_raw)
        else:
            val = int(base)
            values.add(val)
            continue
        for v in range(max(min_v, start), min(max_v, end) + 1, step):
            values.add(v)
    return values or set(range(min_v, max_v + 1))


def compute_next_run(
    *,
    schedule_type: str,
    interval_seconds: int,
    cron_expr: str,
    now: datetime | None = None,
) -> datetime:
    base = (now or datetime.now(UTC)).astimezone(UTC)
    if schedule_type == "cron" and cron_expr.strip():
        parts = cron_expr.strip().split()
        if len(parts) == 5:
            mins = _parse_cron_field(parts[0], 0, 59)
            hours = _parse_cron_field(parts[1], 0, 23)
            doms = _parse_cron_field(parts[2], 1, 31)
            months = _parse_cron_field(parts[3], 1, 12)
            dows = _parse_cron_field(parts[4], 0, 6)
            candidate = (base + timedelta(minutes=1)).replace(second=0, microsecond=0)
            for _ in range(60 * 24 * 32):
                cron_dow = (candidate.weekday() + 1) % 7  # 0=Sunday .. 6=Saturday
                if (
                    candidate.minute in mins
                    and candidate.hour in hours
                    and candidate.day in doms
                    and candidate.month in months
                    and cron_dow in dows
                ):
                    return candidate
                candidate += timedelta(minutes=1)
    return base + timedelta(seconds=max(10, int(interval_seconds or 300)))


def _validate_webhook_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AppError("automation.invalid_webhook_url", status_code=422)
    return url.strip()


def _serialize_rule(row: AutomationRule) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "org_id": str(row.org_id),
        "name": row.name,
        "description": row.description,
        "is_active": row.is_active,
        "trigger_event": row.trigger_event,
        "condition_json": row.condition_json or {},
        "action_type": row.action_type,
        "action_config_json": row.action_config_json or {},
        "priority": row.priority,
        "run_count": row.run_count,
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else "",
        "created_at": row.created_at.isoformat(),
    }


def _serialize_run(row: AutomationRun) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "rule_id": str(row.rule_id),
        "trigger_event": row.trigger_event,
        "status": row.status,
        "duration_ms": row.duration_ms,
        "payload": row.payload_json or {},
        "result": row.result_json or {},
        "error_message": row.error_message,
        "created_at": row.created_at.isoformat(),
    }


def _serialize_job(row: ScheduledJob) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "org_id": str(row.org_id),
        "name": row.name,
        "description": row.description,
        "is_active": row.is_active,
        "schedule_type": row.schedule_type,
        "interval_seconds": row.interval_seconds,
        "cron_expr": row.cron_expr,
        "action_type": row.action_type,
        "action_config_json": row.action_config_json or {},
        "next_run_at": row.next_run_at.isoformat() if row.next_run_at else "",
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else "",
        "last_status": row.last_status,
        "last_error": row.last_error,
        "run_count": row.run_count,
        "created_at": row.created_at.isoformat(),
    }


class AutomationEngine:
    """
    Event-driven Automation Engine listening on EventBus (`*`) and executing
    LangGraph Agents, Webhooks, Unified Chatter AI notes, or chained events
    strictly inside each tenant's FORCE RLS boundary.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        chatter: ChatterService,
        agent_runtime: DurableAgentRuntime,
        event_bus: EventBus,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._sf = session_factory
        self._chatter = chatter
        self._agent_runtime = agent_runtime
        self._bus = event_bus
        self._http_transport = http_transport
        self._custom_handlers: dict[str, ActionHandler] = {}

    def register_action_handler(self, action_type: str, handler: ActionHandler) -> None:
        """Register a module-provided async handler for custom automation or scheduled job actions."""
        self._custom_handlers[action_type.strip()] = handler

    def register_on_bus(self) -> None:
        async def _listener(event: DomainEvent) -> None:
            await self.handle_event(event)

        self._bus.subscribe("*", _listener)

    async def list_rules(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(
                    select(AutomationRule).order_by(AutomationRule.priority.asc(), AutomationRule.created_at.desc())
                )
            ).scalars().all()
        return [_serialize_rule(r) for r in rows]

    async def get_rule(self, org_id: UUID, rule_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (
                await session.execute(select(AutomationRule).where(AutomationRule.id == rule_id))
            ).scalar_one_or_none()
            if row is None:
                raise AppError("automation.rule_not_found", status_code=404)
            return _serialize_rule(row)

    async def create_rule(
        self,
        *,
        org_id: UUID,
        name: str,
        trigger_event: str,
        action_type: str,
        action_config: dict[str, Any] | None = None,
        condition: dict[str, Any] | None = None,
        description: str = "",
        is_active: bool = True,
        priority: int = 10,
    ) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            rule = AutomationRule(
                org_id=org_id,
                name=name.strip(),
                description=description.strip(),
                is_active=is_active,
                trigger_event=trigger_event.strip(),
                condition_json=dict(condition or {}),
                action_type=action_type.strip(),
                action_config_json=dict(action_config or {}),
                priority=priority,
            )
            session.add(rule)
            await session.flush()
            return _serialize_rule(rule)

    async def update_rule(
        self,
        *,
        org_id: UUID,
        rule_id: UUID,
        name: str,
        trigger_event: str,
        action_type: str,
        action_config: dict[str, Any] | None = None,
        condition: dict[str, Any] | None = None,
        description: str = "",
        is_active: bool = True,
        priority: int = 10,
    ) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            rule = (
                await session.execute(select(AutomationRule).where(AutomationRule.id == rule_id))
            ).scalar_one_or_none()
            if rule is None:
                raise AppError("automation.rule_not_found", status_code=404)
            rule.name = name.strip()
            rule.description = description.strip()
            rule.is_active = is_active
            rule.trigger_event = trigger_event.strip()
            rule.condition_json = dict(condition or {})
            rule.action_type = action_type.strip()
            rule.action_config_json = dict(action_config or {})
            rule.priority = priority
            await session.flush()
            return _serialize_rule(rule)

    async def toggle_rule(self, org_id: UUID, rule_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            rule = (
                await session.execute(select(AutomationRule).where(AutomationRule.id == rule_id))
            ).scalar_one_or_none()
            if rule is None:
                raise AppError("automation.rule_not_found", status_code=404)
            rule.is_active = not rule.is_active
            await session.flush()
            return _serialize_rule(rule)

    async def delete_rule(self, org_id: UUID, rule_id: UUID) -> None:
        async with tenant_transaction(org_id, self._sf) as session:
            await session.execute(delete(AutomationRule).where(AutomationRule.id == rule_id))

    async def list_runs(self, org_id: UUID, *, rule_id: UUID | None = None, limit: int = 30) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            stmt = select(AutomationRun).order_by(AutomationRun.created_at.desc()).limit(limit)
            if rule_id is not None:
                stmt = stmt.where(AutomationRun.rule_id == rule_id)
            rows = (await session.execute(stmt)).scalars().all()
        return [_serialize_run(r) for r in rows]

    async def execute_action(
        self,
        *,
        org_id: UUID,
        actor_id: UUID | None,
        action_type: str,
        action_config: dict[str, Any],
        payload: dict[str, Any],
        trigger_name: str,
    ) -> tuple[str, dict[str, Any]]:
        """Execute one automation or scheduled-job action and return `(status, result_dict)`."""
        if action_type == "run_agent":
            return await self._exec_run_agent(org_id, actor_id, action_config, payload, trigger_name)
        if action_type == "post_chatter":
            return await self._exec_post_chatter(org_id, actor_id, action_config, payload)
        if action_type == "webhook":
            return await self._exec_webhook(org_id, action_config, payload, trigger_name)
        if action_type == "emit_event":
            return await self._exec_emit_event(org_id, action_config, payload)
        custom = self._custom_handlers.get(action_type)
        if custom is not None:
            return await custom(org_id, actor_id, action_config, payload, trigger_name)
        raise AppError("automation.unsupported_action", status_code=422, params={"action": action_type})

    async def _exec_run_agent(
        self,
        org_id: UUID,
        actor_id: UUID | None,
        cfg: dict[str, Any],
        payload: dict[str, Any],
        trigger_name: str,
    ) -> tuple[str, dict[str, Any]]:
        graph_name = str(cfg.get("graph_name") or "lead_automation_agent")
        prompt = render_template_str(str(cfg.get("prompt_template") or ""), payload)
        agent_payload = {
            "action_name": str(cfg.get("action_name") or graph_name),
            "trigger_event": trigger_name,
            "prompt": prompt,
            **payload,
        }
        run = await self._agent_runtime.start_run(
            org_id=org_id,
            user_id=actor_id or _SYSTEM_USER_UUID,
            graph_name=graph_name,
            payload=agent_payload,
        )
        model_name = str(payload.get("model") or cfg.get("model") or "")
        record_id = str(payload.get("record_id") or payload.get("contact_id") or "")
        if model_name and record_id:
            note = render_template_str(
                str(
                    cfg.get("chatter_template")
                    or f"🤖 تم تشغيل وكيل الذكاء الاصطناعي ({graph_name}) تلقائياً — حالة الموافقة: {run['status']} | Thread: {run['thread_id']}"
                ),
                {**payload, "thread_id": run["thread_id"], "agent_status": run["status"]},
            )
            await self._chatter.post_message(
                org_id=org_id,
                model_name=model_name,
                record_id=record_id,
                body=note,
                message_type="ai_note",
                author_name=f"AI Agent ({graph_name})",
            )
        status = "waiting_approval" if run["status"] == "awaiting_approval" else "succeeded"
        return status, {"thread_id": run["thread_id"], "run_id": run["run_id"], "agent_status": run["status"]}

    async def _exec_post_chatter(
        self,
        org_id: UUID,
        actor_id: UUID | None,
        cfg: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        model_name = str(payload.get("model") or cfg.get("model") or "system.event")
        record_id = str(payload.get("record_id") or payload.get("contact_id") or "global")
        body = render_template_str(str(cfg.get("message_template") or "Automation triggered."), payload)
        msg = await self._chatter.post_message(
            org_id=org_id,
            model_name=model_name,
            record_id=record_id,
            body=body,
            message_type=str(cfg.get("message_type") or "ai_note"),
            author_id=actor_id,
            author_name=str(cfg.get("author_name") or "Automation Engine"),
        )
        return "succeeded", {"message_id": msg["id"]}

    async def _exec_webhook(
        self,
        org_id: UUID,
        cfg: dict[str, Any],
        payload: dict[str, Any],
        trigger_name: str,
    ) -> tuple[str, dict[str, Any]]:
        url = _validate_webhook_url(str(cfg.get("webhook_url") or ""))
        body = {"event": trigger_name, "org_id": str(org_id), "payload": payload}
        async with httpx.AsyncClient(timeout=10.0, transport=self._http_transport) as client:
            resp = await client.post(url, json=body)
        if resp.status_code >= 400:
            raise AppError("automation.webhook_failed", status_code=502, params={"status": resp.status_code})
        return "succeeded", {"webhook_url": url, "http_status": resp.status_code}

    async def _exec_emit_event(
        self,
        org_id: UUID,
        cfg: dict[str, Any],
        payload: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        next_event = str(cfg.get("event_name") or "").strip()
        if not next_event:
            raise AppError("automation.missing_event_name", status_code=422)
        depth = int(payload.get("_automation_depth", 0)) + 1
        chained_payload = {**payload, "_automation_depth": depth}
        await self._bus.publish(DomainEvent(name=next_event, org_id=org_id, payload=chained_payload))
        return "succeeded", {"emitted_event": next_event}

    async def handle_event(self, event: DomainEvent) -> list[dict[str, Any]]:
        """Evaluate and execute all matching active AutomationRules for a published DomainEvent."""
        if event.org_id is None or int(event.payload.get("_automation_depth", 0)) >= _MAX_EVENT_CHAIN_DEPTH:
            return []
        org_id = event.org_id

        async with tenant_transaction(org_id, self._sf) as session:
            rules = (
                await session.execute(
                    select(AutomationRule)
                    .where(
                        AutomationRule.is_active.is_(True),
                        or_(
                            AutomationRule.trigger_event == event.name,
                            AutomationRule.trigger_event == "*",
                        ),
                    )
                    .order_by(AutomationRule.priority.asc())
                )
            ).scalars().all()
            matching = [
                (r.id, r.action_type, dict(r.action_config_json or {}))
                for r in rules
                if matches_condition(event.payload, r.condition_json)
            ]

        actor_raw = event.payload.get("actor_id")
        actor_id: UUID | None = None
        if actor_raw:
            with contextlib.suppress(ValueError):
                actor_id = UUID(str(actor_raw))

        runs_out: list[dict[str, Any]] = []
        for rule_id, action_type, action_cfg in matching:
            started = time.perf_counter()
            status = "succeeded"
            result_data: dict[str, Any] = {}
            err_msg = ""
            try:
                status, result_data = await self.execute_action(
                    org_id=org_id,
                    actor_id=actor_id,
                    action_type=action_type,
                    action_config=action_cfg,
                    payload=event.payload,
                    trigger_name=event.name,
                )
            except Exception as exc:  # noqa: BLE001
                status = "failed"
                err_msg = str(exc)
                logger.warning("automation_rule_failed", rule_id=str(rule_id), error=err_msg)

            duration_ms = int((time.perf_counter() - started) * 1000)
            now = datetime.now(UTC)
            async with tenant_transaction(org_id, self._sf) as session:
                run_rec = AutomationRun(
                    org_id=org_id,
                    rule_id=rule_id,
                    trigger_event=event.name,
                    status=status,
                    duration_ms=duration_ms,
                    payload_json=event.payload,
                    result_json=result_data,
                    error_message=err_msg,
                )
                session.add(run_rec)
                rule_row = (
                    await session.execute(select(AutomationRule).where(AutomationRule.id == rule_id))
                ).scalar_one_or_none()
                if rule_row is not None:
                    rule_row.run_count = int(rule_row.run_count or 0) + 1
                    rule_row.last_run_at = now
                await session.flush()
                runs_out.append(_serialize_run(run_rec))

        return runs_out


class SchedulerService:
    """
    Durable PostgreSQL-backed Scheduled Jobs engine using `FOR UPDATE SKIP LOCKED`
    strictly inside per-tenant RLS transactions (zero BYPASSRLS, zero external broker).
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        automation_engine: AutomationEngine,
        poll_seconds: int = 15,
    ) -> None:
        self._sf = session_factory
        self._automation = automation_engine
        self._poll_seconds = max(2, poll_seconds)
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def list_jobs(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(ScheduledJob).order_by(ScheduledJob.created_at.desc()))
            ).scalars().all()
        return [_serialize_job(r) for r in rows]

    async def get_job(self, org_id: UUID, job_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (
                await session.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))
            ).scalar_one_or_none()
            if row is None:
                raise AppError("scheduler.job_not_found", status_code=404)
            return _serialize_job(row)

    async def create_job(
        self,
        *,
        org_id: UUID,
        name: str,
        schedule_type: str = "interval",
        interval_seconds: int = 300,
        cron_expr: str = "",
        action_type: str = "run_agent",
        action_config: dict[str, Any] | None = None,
        description: str = "",
        is_active: bool = True,
        next_run_at: datetime | None = None,
    ) -> dict[str, Any]:
        scheduled_next = next_run_at or compute_next_run(
            schedule_type=schedule_type,
            interval_seconds=interval_seconds,
            cron_expr=cron_expr,
        )
        async with tenant_transaction(org_id, self._sf) as session:
            job = ScheduledJob(
                org_id=org_id,
                name=name.strip(),
                description=description.strip(),
                is_active=is_active,
                schedule_type=schedule_type,
                interval_seconds=max(10, int(interval_seconds or 300)),
                cron_expr=cron_expr.strip(),
                action_type=action_type,
                action_config_json=dict(action_config or {}),
                next_run_at=scheduled_next,
            )
            session.add(job)
            await session.flush()
            return _serialize_job(job)

    async def toggle_job(self, org_id: UUID, job_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            job = (
                await session.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))
            ).scalar_one_or_none()
            if job is None:
                raise AppError("scheduler.job_not_found", status_code=404)
            job.is_active = not job.is_active
            await session.flush()
            return _serialize_job(job)

    async def delete_job(self, org_id: UUID, job_id: UUID) -> None:
        async with tenant_transaction(org_id, self._sf) as session:
            await session.execute(delete(ScheduledJob).where(ScheduledJob.id == job_id))

    async def _run_claimed_job(
        self,
        *,
        org_id: UUID,
        job_id: UUID,
        job_name: str,
        action_type: str,
        action_config: dict[str, Any],
        actor_id: UUID | None = None,
    ) -> dict[str, Any]:
        status = "succeeded"
        err_msg = ""
        result_data: dict[str, Any] = {}
        try:
            status, result_data = await self._automation.execute_action(
                org_id=org_id,
                actor_id=actor_id,
                action_type=action_type,
                action_config=action_config,
                payload={"scheduled_job_id": str(job_id), "scheduled_job_name": job_name},
                trigger_name=f"cron:{job_name}",
            )
        except Exception as exc:  # noqa: BLE001
            status = "failed"
            err_msg = str(exc)

        now = datetime.now(UTC)
        async with tenant_transaction(org_id, self._sf) as session:
            job = (
                await session.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))
            ).scalar_one_or_none()
            if job is None:
                raise AppError("scheduler.job_not_found", status_code=404)
            job.last_run_at = now
            job.last_status = status
            job.last_error = err_msg
            job.run_count = int(job.run_count or 0) + 1
            job.next_run_at = compute_next_run(
                schedule_type=job.schedule_type,
                interval_seconds=job.interval_seconds,
                cron_expr=job.cron_expr,
                now=now,
            )
            await session.flush()
            serialized = _serialize_job(job)
        return {"job": serialized, "status": status, "result": result_data, "error": err_msg}

    async def run_job_now(
        self,
        *,
        org_id: UUID,
        job_id: UUID,
        actor_id: UUID | None = None,
    ) -> dict[str, Any]:
        job = await self.get_job(org_id, job_id)
        return await self._run_claimed_job(
            org_id=org_id,
            job_id=job_id,
            job_name=job["name"],
            action_type=job["action_type"],
            action_config=job["action_config_json"],
            actor_id=actor_id,
        )

    async def run_due_jobs_once(self) -> int:
        """
        Scan active organizations and claim due jobs per-tenant using `FOR UPDATE SKIP LOCKED`
        inside strict RLS transactions (zero BYPASSRLS).
        """
        async with unscoped_transaction(self._sf) as session:
            org_ids = list(
                (
                    await session.execute(select(Organization.id).where(Organization.is_active.is_(True)))
                ).scalars().all()
            )

        executed = 0
        now = datetime.now(UTC)
        for org_id in org_ids:
            claimed: list[tuple[UUID, str, str, dict[str, Any]]] = []
            async with tenant_transaction(org_id, self._sf) as session:
                due_rows = (
                    await session.execute(
                        select(ScheduledJob)
                        .where(
                            ScheduledJob.is_active.is_(True),
                            ScheduledJob.next_run_at.is_not(None),
                            ScheduledJob.next_run_at <= now,
                        )
                        .with_for_update(skip_locked=True)
                        .limit(20)
                    )
                ).scalars().all()
                for row in due_rows:
                    row.next_run_at = compute_next_run(
                        schedule_type=row.schedule_type,
                        interval_seconds=row.interval_seconds,
                        cron_expr=row.cron_expr,
                        now=now,
                    )
                    row.last_status = "running"
                    claimed.append((row.id, row.name, row.action_type, dict(row.action_config_json or {})))

            for job_id, job_name, action_type, action_cfg in claimed:
                await self._run_claimed_job(
                    org_id=org_id,
                    job_id=job_id,
                    job_name=job_name,
                    action_type=action_type,
                    action_config=action_cfg,
                )
                executed += 1
        return executed

    def start_background_loop(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()

        async def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    await self.run_due_jobs_once()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("scheduler_tick_error", error=str(exc))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_seconds)

        self._task = asyncio.create_task(_loop(), name="aifw-scheduler-loop")

    async def stop_background_loop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
