"""Odoo-style generic `BaseCRUDService` with Domain search, lifecycle hooks, archive, copy & audited `sudo()`.

Lives cleanly in `framework.runtime` (zero upward imports); higher layers inject optional
record-scope filter callables and audit loggers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Generic, TypeVar
from uuid import UUID

from sqlalchemy import asc, desc, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction
from framework.runtime.domain import compile_domain

TModel = TypeVar("TModel")
ScopeFilterFn = Callable[[Any, type[Any], OrgContext], Any]
AuditFn = Callable[[AsyncSession, OrgContext, str, str, str, dict[str, Any]], Awaitable[None]]

_SYSTEM_READONLY_FIELDS = frozenset({"id", "org_id", "created_at", "updated_at"})


def _serialize_scalar(val: Any) -> Any:
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (bytes, bytearray)):
        return f"<binary:{len(val)}B>"
    return val


@dataclass(slots=True)
class RegisteredModelSpec:
    """Metadata registered in `ModelRegistry` for Auto-CRUD REST API & Auto-MCP exposure."""

    model_name: str
    service: BaseCRUDService[Any]
    permission_resource: str
    description: str = ""
    expose_api: bool = True
    expose_mcp: bool = True
    write_requires_hitl: bool = True


class ModelRegistry:
    """Central registry of CRUD-enabled business models (zero static framework->modules imports)."""

    def __init__(self) -> None:
        self._models: dict[str, RegisteredModelSpec] = {}

    def register(self, spec: RegisteredModelSpec) -> None:
        key = spec.model_name.strip().lower()
        if not key:
            raise ValueError("model_name must not be empty")
        self._models[key] = spec

    def get(self, model_name: str) -> RegisteredModelSpec | None:
        return self._models.get(model_name.strip().lower())

    def list_specs(self) -> list[RegisteredModelSpec]:
        return [self._models[k] for k in sorted(self._models.keys())]


class BaseCRUDService(Generic[TModel]):
    """
    Generic, FORCE-RLS-enforced ORM service providing Odoo-style record lifecycle:
    `search_read`, `read`, `name_search`, `create`, `write`, `unlink`, `archive`, `unarchive`, `copy`,
    plus field-level server permissions, Chatter field tracking, DomainEvents, and audited `sudo()`.
    """

    model_cls: type[TModel]
    model_name: str = ""
    display_field: str = "name"
    tracked_fields: tuple[str, ...] = ()
    writable_fields: frozenset[str] | None = None
    readonly_fields: frozenset[str] = frozenset()
    field_permissions: dict[str, str] = {}

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        model_cls: type[TModel] | None = None,
        model_name: str | None = None,
        display_field: str | None = None,
        tracked_fields: tuple[str, ...] | None = None,
        writable_fields: frozenset[str] | None = None,
        readonly_fields: frozenset[str] | None = None,
        field_permissions: dict[str, str] | None = None,
        event_bus: EventBus | None = None,
        chatter: ChatterService | None = None,
        scope_filter: ScopeFilterFn | None = None,
        audit_fn: AuditFn | None = None,
    ) -> None:
        self._sf = session_factory
        if model_cls is not None:
            self.model_cls = model_cls
        if model_name is not None:
            self.model_name = model_name
        if display_field is not None:
            self.display_field = display_field
        if tracked_fields is not None:
            self.tracked_fields = tracked_fields
        if writable_fields is not None:
            self.writable_fields = writable_fields
        if readonly_fields is not None:
            self.readonly_fields = readonly_fields
        if field_permissions is not None:
            self.field_permissions = dict(field_permissions)
        self._bus = event_bus
        self._chatter = chatter
        self._scope_filter = scope_filter
        self._audit_fn = audit_fn
        self._column_names: set[str] = {c.key for c in inspect(self.model_cls).column_attrs}

    @property
    def column_names(self) -> set[str]:
        return set(self._column_names)

    def display_name(self, record: TModel) -> str:
        val = getattr(record, self.display_field, None)
        if val:
            return str(val)
        return str(getattr(record, "id", ""))

    def serialize(self, record: TModel) -> dict[str, Any]:
        data = {col: _serialize_scalar(getattr(record, col, None)) for col in sorted(self._column_names)}
        data["display_name"] = self.display_name(record)
        return data

    def _sanitize_write_values(self, ctx: OrgContext, values: dict[str, Any]) -> dict[str, Any]:
        cleaned: dict[str, Any] = {}
        allowed = (
            set(self.writable_fields)
            if self.writable_fields is not None
            else (self._column_names - _SYSTEM_READONLY_FIELDS - set(self.readonly_fields))
        )
        for key, val in values.items():
            if key in _SYSTEM_READONLY_FIELDS or key in self.readonly_fields:
                raise AppError("crud.field_readonly", status_code=403, params={"field": key})
            if key not in allowed:
                raise AppError("crud.field_not_writable", status_code=422, params={"field": key})
            req_perm = self.field_permissions.get(key)
            if req_perm and ":" in req_perm:
                res, act = req_perm.split(":", 1)
                if not ctx.has_permission(res, act):
                    raise AppError("crud.field_forbidden", status_code=403, params={"field": key})
            cleaned[key] = val
        return cleaned

    async def _maybe_audit_sudo(
        self,
        session: AsyncSession,
        ctx: OrgContext,
        action: str,
        record_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if not ctx.is_sudo or self._audit_fn is None:
            return
        meta = {"sudo_reason": ctx.sudo_reason, **(metadata or {})}
        await self._audit_fn(session, ctx, f"sudo.{action}", self.model_name, record_id, meta)

    # --- Overridable Lifecycle Hooks ---
    async def before_create(self, ctx: OrgContext, values: dict[str, Any]) -> dict[str, Any]:
        _ = ctx
        return values

    async def after_create(self, ctx: OrgContext, record: dict[str, Any]) -> None:
        _ = (ctx, record)

    async def before_write(self, ctx: OrgContext, record: TModel, values: dict[str, Any]) -> dict[str, Any]:
        _ = (ctx, record)
        return values

    async def after_write(self, ctx: OrgContext, record: dict[str, Any], old_values: dict[str, Any]) -> None:
        _ = (ctx, record, old_values)

    async def before_unlink(self, ctx: OrgContext, record: TModel) -> None:
        _ = (ctx, record)

    async def after_unlink(self, ctx: OrgContext, record_id: UUID) -> None:
        _ = (ctx, record_id)

    def _apply_order_by(self, stmt: Any, order_by: str | None) -> Any:
        if not order_by:
            if "created_at" in self._column_names:
                return stmt.order_by(desc(getattr(self.model_cls, "created_at")))
            return stmt
        raw = order_by.strip()
        direction = "asc"
        if ":" in raw:
            field_name, direction = raw.split(":", 1)
        elif " " in raw:
            field_name, direction = raw.split(None, 1)
        else:
            field_name = raw
        field_name = field_name.strip()
        if field_name not in self._column_names:
            raise AppError("crud.invalid_order_by", status_code=422, params={"order_by": order_by})
        col = getattr(self.model_cls, field_name)
        return stmt.order_by(desc(col) if direction.strip().lower() == "desc" else asc(col))

    async def search_read(
        self,
        ctx: OrgContext,
        *,
        domain: Sequence[Any] | None = None,
        order_by: str | None = None,
        limit: int = 50,
        offset: int = 0,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        safe_offset = max(0, int(offset))
        stmt = select(self.model_cls)
        if "active" in self._column_names and not include_archived:
            stmt = stmt.where(getattr(self.model_cls, "active").is_(True))
        clause = compile_domain(self.model_cls, domain, allowed_fields=self._column_names)
        if clause is not None:
            stmt = stmt.where(clause)
        if self._scope_filter is not None and not ctx.is_sudo:
            stmt = self._scope_filter(stmt, self.model_cls, ctx)
        stmt = self._apply_order_by(stmt, order_by).limit(safe_limit).offset(safe_offset)

        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [self.serialize(r) for r in rows]

    async def name_search(self, ctx: OrgContext, query: str = "", *, limit: int = 10) -> list[dict[str, str]]:
        domain: list[Any] = [(self.display_field, "ilike", query.strip())] if query.strip() else []
        rows = await self.search_read(ctx, domain=domain, limit=limit)
        return [{"id": str(r["id"]), "display_name": str(r["display_name"])} for r in rows]

    async def read(self, ctx: OrgContext, record_id: UUID) -> dict[str, Any]:
        stmt = select(self.model_cls).where(getattr(self.model_cls, "id") == record_id)
        if self._scope_filter is not None and not ctx.is_sudo:
            stmt = self._scope_filter(stmt, self.model_cls, ctx)
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rec = (await session.execute(stmt)).scalar_one_or_none()
            if rec is None:
                raise AppError("crud.not_found", status_code=404, params={"model": self.model_name, "id": str(record_id)})
            return self.serialize(rec)

    async def create(self, ctx: OrgContext, values: dict[str, Any]) -> dict[str, Any]:
        cleaned = self._sanitize_write_values(ctx, values)
        prepared = await self.before_create(ctx, cleaned)
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rec = self.model_cls(org_id=ctx.org_id, **prepared)  # type: ignore[call-arg]
            session.add(rec)
            await session.flush()
            out = self.serialize(rec)
            await self._maybe_audit_sudo(session, ctx, "create", str(out["id"]), {"fields": sorted(prepared.keys())})
        await self.after_create(ctx, out)
        if self._bus is not None and self.model_name:
            await self._bus.publish(
                DomainEvent(name=f"{self.model_name}.created", org_id=ctx.org_id, payload={"id": out["id"]})
            )
        return out

    async def write(self, ctx: OrgContext, record_id: UUID, values: dict[str, Any]) -> dict[str, Any]:
        cleaned = self._sanitize_write_values(ctx, values)
        stmt = select(self.model_cls).where(getattr(self.model_cls, "id") == record_id)
        if self._scope_filter is not None and not ctx.is_sudo:
            stmt = self._scope_filter(stmt, self.model_cls, ctx)
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rec = (await session.execute(stmt)).scalar_one_or_none()
            if rec is None:
                raise AppError("crud.not_found", status_code=404, params={"model": self.model_name, "id": str(record_id)})
            old_vals = self.serialize(rec)
            prepared = await self.before_write(ctx, rec, cleaned)
            for k, v in prepared.items():
                setattr(rec, k, v)
            await session.flush()
            new_vals = self.serialize(rec)
            await self._maybe_audit_sudo(session, ctx, "write", str(record_id), {"fields": sorted(prepared.keys())})

        if self._chatter is not None and self.tracked_fields and self.model_name:
            await self._chatter.track_changes(
                org_id=ctx.org_id,
                model_name=self.model_name,
                record_id=str(record_id),
                author_id=ctx.user_id,
                old_values=old_vals,
                new_values=new_vals,
                tracked_fields=tuple(self.tracked_fields),
            )
        await self.after_write(ctx, new_vals, old_vals)
        if self._bus is not None and self.model_name:
            await self._bus.publish(
                DomainEvent(
                    name=f"{self.model_name}.updated",
                    org_id=ctx.org_id,
                    payload={"id": str(record_id), "fields": sorted(cleaned.keys())},
                )
            )
        return new_vals

    async def unlink(self, ctx: OrgContext, record_id: UUID) -> dict[str, Any]:
        stmt = select(self.model_cls).where(getattr(self.model_cls, "id") == record_id)
        if self._scope_filter is not None and not ctx.is_sudo:
            stmt = self._scope_filter(stmt, self.model_cls, ctx)
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rec = (await session.execute(stmt)).scalar_one_or_none()
            if rec is None:
                raise AppError("crud.not_found", status_code=404, params={"model": self.model_name, "id": str(record_id)})
            await self.before_unlink(ctx, rec)
            await session.delete(rec)
            await session.flush()
            await self._maybe_audit_sudo(session, ctx, "unlink", str(record_id))
        await self.after_unlink(ctx, record_id)
        if self._bus is not None and self.model_name:
            await self._bus.publish(
                DomainEvent(name=f"{self.model_name}.deleted", org_id=ctx.org_id, payload={"id": str(record_id)})
            )
        return {"deleted": True, "id": str(record_id)}

    async def archive(self, ctx: OrgContext, record_id: UUID) -> dict[str, Any]:
        if "active" not in self._column_names:
            raise AppError("crud.archive_not_supported", status_code=422, params={"model": self.model_name})
        return await self.write(ctx, record_id, {"active": False})

    async def unarchive(self, ctx: OrgContext, record_id: UUID) -> dict[str, Any]:
        if "active" not in self._column_names:
            raise AppError("crud.archive_not_supported", status_code=422, params={"model": self.model_name})
        return await self.write(ctx, record_id, {"active": True})

    async def copy(
        self,
        ctx: OrgContext,
        record_id: UUID,
        *,
        defaults: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Duplicate an existing record cleanly with `(Copy)` suffix on display_field."""
        stmt = select(self.model_cls).where(getattr(self.model_cls, "id") == record_id)
        if self._scope_filter is not None and not ctx.is_sudo:
            stmt = self._scope_filter(stmt, self.model_cls, ctx)
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            src = (await session.execute(stmt)).scalar_one_or_none()
            if src is None:
                raise AppError("crud.not_found", status_code=404, params={"model": self.model_name, "id": str(record_id)})
            allowed = (
                set(self.writable_fields)
                if self.writable_fields is not None
                else (self._column_names - _SYSTEM_READONLY_FIELDS - set(self.readonly_fields))
            )
            payload = {col: getattr(src, col) for col in allowed}

        if self.display_field in payload and isinstance(payload[self.display_field], str):
            payload[self.display_field] = f"{payload[self.display_field]} (Copy)"
        if "code" in payload:
            payload["code"] = ""
        if defaults:
            payload.update(defaults)
        return await self.create(ctx, payload)
