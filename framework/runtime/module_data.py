"""Odoo-style External IDs (`ir.model.data` replacement) for idempotent module seed & demo data.

Uses structured JSON/Python records (zero fragile XML/XPath), enforces PostgreSQL `FORCE RLS`
per tenant, supports `noupdate=True`, `is_demo=True`, `ref:<module.key>` cross-references,
and clean module data purge on uninstall.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, String, UniqueConstraint, delete, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.crud import ModelRegistry
from framework.runtime.db import CoreBase, TenantMixin, tenant_transaction


class ExternalIdRecord(CoreBase, TenantMixin):
    """FORCE-RLS-enforced external identifier table (`module.xml_id` -> `(model_name, record_id)`)."""

    __tablename__ = "core_external_ids"
    __table_args__ = (
        UniqueConstraint("org_id", "module", "xml_id", name="uq_core_external_ids_org_mod_xmlid"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    module: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    xml_id: Mapped[str] = mapped_column(String(160), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    record_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, index=True)
    noupdate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


@dataclass(frozen=True, slots=True)
class ExternalRecordSpec:
    """Declarative module data record bound to a stable external identifier (`xml_id`)."""

    xml_id: str
    model_name: str
    values: dict[str, Any]
    noupdate: bool = False
    is_demo: bool = False


def _split_full_xml_id(full_xml_id: str) -> tuple[str, str]:
    cleaned = (full_xml_id or "").strip()
    if "." not in cleaned:
        raise AppError("data.invalid_xml_id", status_code=422, params={"xml_id": full_xml_id})
    mod, key = cleaned.split(".", 1)
    mod, key = mod.strip().lower(), key.strip()
    if not mod or not key:
        raise AppError("data.invalid_xml_id", status_code=422, params={"xml_id": full_xml_id})
    return mod, key


class ExternalDataService:
    """Manages stable module external IDs (`module.key`), idempotent upserts, and uninstall purges."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def ref(self, ctx: OrgContext, full_xml_id: str) -> dict[str, Any]:
        """Resolve `module.key` to its metadata and UUID (raises 404 if absent)."""
        mod, key = _split_full_xml_id(full_xml_id)
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            row = (
                await session.execute(
                    select(ExternalIdRecord).where(
                        ExternalIdRecord.module == mod,
                        ExternalIdRecord.xml_id == key,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise AppError("data.xml_id_not_found", status_code=404, params={"xml_id": full_xml_id})
            return {
                "full_xml_id": f"{row.module}.{row.xml_id}",
                "module": row.module,
                "xml_id": row.xml_id,
                "model_name": row.model_name,
                "record_id": str(row.record_id),
                "noupdate": bool(row.noupdate),
                "is_demo": bool(row.is_demo),
            }

    async def resolve_id(self, ctx: OrgContext, full_xml_id: str) -> UUID | None:
        try:
            info = await self.ref(ctx, full_xml_id)
            return UUID(str(info["record_id"]))
        except AppError as exc:
            if exc.status_code == 404:
                return None
            raise

    async def list_module_ids(self, ctx: OrgContext, module: str) -> list[dict[str, Any]]:
        clean_mod = module.strip().lower()
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rows = (
                await session.execute(
                    select(ExternalIdRecord)
                    .where(ExternalIdRecord.module == clean_mod)
                    .order_by(ExternalIdRecord.created_at.asc())
                )
            ).scalars().all()
        return [
            {
                "full_xml_id": f"{r.module}.{r.xml_id}",
                "model_name": r.model_name,
                "record_id": str(r.record_id),
                "noupdate": bool(r.noupdate),
                "is_demo": bool(r.is_demo),
            }
            for r in rows
        ]

    async def _resolve_value_refs(self, ctx: OrgContext, values: dict[str, Any]) -> dict[str, Any]:
        """Resolve any `'ref:module.key'` placeholders inside a record's values dict into UUIDs."""
        resolved: dict[str, Any] = {}
        for k, v in values.items():
            if isinstance(v, str) and v.startswith("ref:"):
                target_ref = v[4:].strip()
                ref_info = await self.ref(ctx, target_ref)
                resolved[k] = UUID(str(ref_info["record_id"]))
            else:
                resolved[k] = v
        return resolved

    async def load_records(
        self,
        ctx: OrgContext,
        *,
        module: str,
        records: Sequence[ExternalRecordSpec],
        model_registry: ModelRegistry,
        include_demo: bool = False,
    ) -> dict[str, int]:
        """Idempotently load or upgrade external-ID-tracked module records."""
        clean_mod = module.strip().lower()
        stats = {"created": 0, "updated": 0, "skipped_noupdate": 0, "skipped_demo": 0}

        for rec in records:
            if rec.is_demo and not include_demo:
                stats["skipped_demo"] += 1
                continue
            model_spec = model_registry.get(rec.model_name)
            if model_spec is None:
                raise AppError("crud.model_not_found", status_code=404, params={"model": rec.model_name})
            prepared_values = await self._resolve_value_refs(ctx, rec.values)

            async with tenant_transaction(ctx.org_id, self._sf) as session:
                existing = (
                    await session.execute(
                        select(ExternalIdRecord).where(
                            ExternalIdRecord.module == clean_mod,
                            ExternalIdRecord.xml_id == rec.xml_id.strip(),
                        )
                    )
                ).scalar_one_or_none()
                existing_id = existing.record_id if existing is not None else None
                existing_noupdate = bool(existing.noupdate) if existing is not None else False

            if existing_id is None:
                created = await model_spec.service.create(ctx, prepared_values)
                new_rec_id = UUID(str(created["id"]))
                async with tenant_transaction(ctx.org_id, self._sf) as session:
                    session.add(
                        ExternalIdRecord(
                            org_id=ctx.org_id,
                            module=clean_mod,
                            xml_id=rec.xml_id.strip(),
                            model_name=model_spec.model_name,
                            record_id=new_rec_id,
                            noupdate=bool(rec.noupdate),
                            is_demo=bool(rec.is_demo),
                        )
                    )
                stats["created"] += 1
                continue

            if existing_noupdate:
                stats["skipped_noupdate"] += 1
                continue

            # Update existing record; if user manually deleted the record, recreate it cleanly
            try:
                await model_spec.service.write(ctx, existing_id, prepared_values)
                stats["updated"] += 1
            except AppError as exc:
                if exc.status_code != 404:
                    raise
                recreated = await model_spec.service.create(ctx, prepared_values)
                new_rec_id = UUID(str(recreated["id"]))
                async with tenant_transaction(ctx.org_id, self._sf) as session:
                    row = (
                        await session.execute(
                            select(ExternalIdRecord).where(
                                ExternalIdRecord.module == clean_mod,
                                ExternalIdRecord.xml_id == rec.xml_id.strip(),
                            )
                        )
                    ).scalar_one()
                    row.record_id = new_rec_id
                stats["created"] += 1

        return stats

    async def load_module_data_files(
        self,
        ctx: OrgContext,
        *,
        module_name: str,
        module_dir: Path,
        model_registry: ModelRegistry,
        include_demo: bool = False,
    ) -> dict[str, int]:
        """Load optional `data/seed.json` and (when `include_demo=True`) `data/demo.json`."""
        data_dir = module_dir / "data"
        specs: list[ExternalRecordSpec] = []
        for filename, default_demo in (("seed.json", False), ("demo.json", True)):
            fpath = data_dir / filename
            if not fpath.is_file():
                continue
            raw_list = json.loads(fpath.read_text(encoding="utf-8"))
            if not isinstance(raw_list, list):
                continue
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                specs.append(
                    ExternalRecordSpec(
                        xml_id=str(item["xml_id"]),
                        model_name=str(item["model"]),
                        values=dict(item.get("values") or {}),
                        noupdate=bool(item.get("noupdate", False)),
                        is_demo=bool(item.get("is_demo", default_demo)),
                    )
                )
        if not specs:
            return {"created": 0, "updated": 0, "skipped_noupdate": 0, "skipped_demo": 0}
        return await self.load_records(
            ctx,
            module=module_name,
            records=specs,
            model_registry=model_registry,
            include_demo=include_demo,
        )

    async def purge_module_data(
        self,
        ctx: OrgContext,
        *,
        module: str,
        model_registry: ModelRegistry,
    ) -> dict[str, int]:
        """Delete all records tracked under `module` (reverse order) and remove `core_external_ids` rows."""
        clean_mod = module.strip().lower()
        async with tenant_transaction(ctx.org_id, self._sf) as session:
            rows = list(
                (
                    await session.execute(
                        select(ExternalIdRecord)
                        .where(ExternalIdRecord.module == clean_mod)
                        .order_by(ExternalIdRecord.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            targets = [(r.model_name, r.record_id) for r in rows]

        unlinked = 0
        for model_name, record_id in targets:
            spec = model_registry.get(model_name)
            if spec is None:
                continue
            try:
                await spec.service.unlink(ctx, record_id)
                unlinked += 1
            except AppError as exc:
                if exc.status_code != 404:
                    raise

        async with tenant_transaction(ctx.org_id, self._sf) as session:
            res = await session.execute(delete(ExternalIdRecord).where(ExternalIdRecord.module == clean_mod))
            removed_ids = int(res.rowcount or 0)  # type: ignore[attr-defined]
        return {"unlinked_records": unlinked, "removed_external_ids": removed_ids}


__all__ = [
    "ExternalDataService",
    "ExternalIdRecord",
    "ExternalRecordSpec",
]
