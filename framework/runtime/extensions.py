"""Cross-module Model Extension system (Odoo `_inherit` replacement without modifying target tables).

Allows Module B to add extra tenant-isolated fields, computed fields, onchange handlers,
Python constraints, and lifecycle hooks (`before_create`, `after_create`, `before_write`,
`after_write`, `before_unlink`, `after_unlink`) to any model registered by Module A.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import String, UniqueConstraint, delete, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.db import CoreBase, TenantMixin
from framework.runtime.model_logic import ComputedFieldSpec, ConstraintSpec, OnchangeHandlerSpec

BeforeCreateHook = Callable[[OrgContext, dict[str, Any]], Awaitable[dict[str, Any]]]
AfterCreateHook = Callable[[OrgContext, dict[str, Any]], Awaitable[None]]
BeforeWriteHook = Callable[[OrgContext, Any, dict[str, Any]], Awaitable[dict[str, Any]]]
AfterWriteHook = Callable[[OrgContext, dict[str, Any], dict[str, Any]], Awaitable[None]]
BeforeUnlinkHook = Callable[[OrgContext, Any], Awaitable[None]]
AfterUnlinkHook = Callable[[OrgContext, UUID], Awaitable[None]]


class ModelExtensionRecord(CoreBase, TenantMixin):
    """FORCE-RLS-enforced JSONB storage for cross-module extension fields."""

    __tablename__ = "core_model_extensions"
    __table_args__ = (
        UniqueConstraint(
            "org_id",
            "model_name",
            "record_id",
            "extension_module",
            name="uq_core_model_extensions_record_mod",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    record_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    extension_module: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    extra_values_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


@dataclass(frozen=True, slots=True)
class ExtensionFieldSpec:
    """Declarative extra field contributed by an extending module onto another module's model."""

    name: str
    field_type: str = "char"  # char | text | integer | monetary | boolean | selection | json
    default: Any = None
    required: bool = False
    readonly: bool = False
    permission: str = ""  # optional "resource:action" enforced server-side


@dataclass(slots=True)
class ModelExtension:
    """Programmatic cross-module model extension registered via `extend_models` hook."""

    target_model: str
    module_name: str
    extra_fields: tuple[ExtensionFieldSpec, ...] = ()
    computed_fields: tuple[ComputedFieldSpec, ...] = ()
    onchange_handlers: tuple[OnchangeHandlerSpec, ...] = ()
    constraints: tuple[ConstraintSpec, ...] = ()
    before_create: BeforeCreateHook | None = None
    after_create: AfterCreateHook | None = None
    before_write: BeforeWriteHook | None = None
    after_write: AfterWriteHook | None = None
    before_unlink: BeforeUnlinkHook | None = None
    after_unlink: AfterUnlinkHook | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class ModelExtensionRegistry:
    """Registry holding cross-module model extensions in topological module load order."""

    def __init__(self) -> None:
        self._extensions: dict[str, list[ModelExtension]] = {}

    def register(self, ext: ModelExtension) -> None:
        key = ext.target_model.strip().lower()
        if not key or not ext.module_name.strip():
            raise ValueError("ModelExtension requires target_model and module_name")
        bucket = self._extensions.setdefault(key, [])
        # Replace existing extension from the same module if re-registered
        bucket[:] = [e for e in bucket if e.module_name != ext.module_name]
        bucket.append(ext)

    def unregister_module(self, module_name: str) -> int:
        """Remove all extensions registered by `module_name` (used on uninstall)."""
        clean = module_name.strip().lower()
        removed = 0
        for bucket in self._extensions.values():
            before = len(bucket)
            bucket[:] = [e for e in bucket if e.module_name.strip().lower() != clean]
            removed += before - len(bucket)
        return removed

    def get_for_model(self, model_name: str) -> list[ModelExtension]:
        return list(self._extensions.get(model_name.strip().lower(), []))

    def extra_field_specs(self, model_name: str) -> dict[str, tuple[str, ExtensionFieldSpec]]:
        """Map `{field_name: (module_name, ExtensionFieldSpec)}` for all extensions targeting `model_name`."""
        out: dict[str, tuple[str, ExtensionFieldSpec]] = {}
        for ext in self.get_for_model(model_name):
            for spec in ext.extra_fields:
                out[spec.name] = (ext.module_name, spec)
        return out

    def computed_specs(self, model_name: str) -> list[ComputedFieldSpec]:
        out: list[ComputedFieldSpec] = []
        for ext in self.get_for_model(model_name):
            out.extend(ext.computed_fields)
        return out

    def onchange_specs(self, model_name: str) -> list[OnchangeHandlerSpec]:
        out: list[OnchangeHandlerSpec] = []
        for ext in self.get_for_model(model_name):
            out.extend(ext.onchange_handlers)
        return out

    def constraint_specs(self, model_name: str) -> list[ConstraintSpec]:
        out: list[ConstraintSpec] = []
        for ext in self.get_for_model(model_name):
            out.extend(ext.constraints)
        return out


async def save_extension_values(
    session: AsyncSession,
    *,
    org_id: UUID,
    model_name: str,
    record_id: UUID,
    values_by_module: dict[str, dict[str, Any]],
) -> None:
    """Persist per-module extension field values inside the caller's active tenant transaction."""
    clean_model = model_name.strip().lower()
    for mod_name, mod_vals in values_by_module.items():
        if not mod_vals:
            continue
        existing = (
            await session.execute(
                select(ModelExtensionRecord).where(
                    ModelExtensionRecord.model_name == clean_model,
                    ModelExtensionRecord.record_id == record_id,
                    ModelExtensionRecord.extension_module == mod_name,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                ModelExtensionRecord(
                    org_id=org_id,
                    model_name=clean_model,
                    record_id=record_id,
                    extension_module=mod_name,
                    extra_values_json=dict(mod_vals),
                )
            )
        else:
            merged = dict(existing.extra_values_json or {})
            merged.update(mod_vals)
            existing.extra_values_json = merged
    await session.flush()


async def load_extension_values_map(
    session: AsyncSession,
    *,
    model_name: str,
    record_ids: list[UUID],
    registry: ModelExtensionRegistry,
) -> dict[UUID, dict[str, Any]]:
    """Batch-load extension field values + defaults for one or more records inside tenant transaction."""
    if not record_ids:
        return {}
    specs = registry.extra_field_specs(model_name)
    if not specs:
        return {}
    defaults = {fname: spec.default for fname, (_mod, spec) in specs.items()}
    result: dict[UUID, dict[str, Any]] = {rid: dict(defaults) for rid in record_ids}

    rows = (
        await session.execute(
            select(ModelExtensionRecord).where(
                ModelExtensionRecord.model_name == model_name.strip().lower(),
                ModelExtensionRecord.record_id.in_(record_ids),
            )
        )
    ).scalars().all()
    for row in rows:
        target = result.get(row.record_id)
        if target is not None and isinstance(row.extra_values_json, dict):
            for k, v in row.extra_values_json.items():
                if k in specs:
                    target[k] = v
    return result


async def delete_extension_values(
    session: AsyncSession,
    *,
    model_name: str,
    record_id: UUID,
) -> None:
    """Remove all extension rows belonging to a deleted record."""
    await session.execute(
        delete(ModelExtensionRecord).where(
            ModelExtensionRecord.model_name == model_name.strip().lower(),
            ModelExtensionRecord.record_id == record_id,
        )
    )


async def purge_module_extension_records(session: AsyncSession, *, module_name: str) -> int:
    """Delete all tenant extension rows owned by `module_name` (used during uninstall)."""
    res = await session.execute(
        delete(ModelExtensionRecord).where(ModelExtensionRecord.extension_module == module_name.strip().lower())
    )
    return int(res.rowcount or 0)  # type: ignore[attr-defined]


def split_and_validate_extension_values(
    *,
    ctx: OrgContext,
    model_name: str,
    values: dict[str, Any],
    registry: ModelExtensionRegistry | None,
    is_create: bool,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Split incoming values into `(core_values, ext_values_by_module)` with server-side RBAC/required checks."""
    if registry is None:
        return dict(values), {}
    field_map = registry.extra_field_specs(model_name)
    if not field_map:
        return dict(values), {}

    core_vals: dict[str, Any] = {}
    by_mod: dict[str, dict[str, Any]] = {}
    for key, val in values.items():
        if key not in field_map:
            core_vals[key] = val
            continue
        mod_name, spec = field_map[key]
        if spec.readonly:
            raise AppError("crud.field_readonly", status_code=403, params={"field": key})
        if spec.permission and ":" in spec.permission:
            res, act = spec.permission.split(":", 1)
            if not ctx.has_permission(res, act):
                raise AppError("crud.field_forbidden", status_code=403, params={"field": key})
        by_mod.setdefault(mod_name, {})[key] = val

    if is_create:
        for fname, (mod_name, spec) in field_map.items():
            if fname in values:
                continue
            if spec.required and spec.default is None:
                raise AppError(
                    "validation.failed",
                    status_code=422,
                    params={"fields": [{"field": fname, "message": "Required extension field"}]},
                )
            if spec.default is not None:
                by_mod.setdefault(mod_name, {})[fname] = spec.default
    return core_vals, by_mod


__all__ = [
    "ExtensionFieldSpec",
    "ModelExtension",
    "ModelExtensionRecord",
    "ModelExtensionRegistry",
    "delete_extension_values",
    "load_extension_values_map",
    "purge_module_extension_records",
    "save_extension_values",
    "split_and_validate_extension_values",
]
