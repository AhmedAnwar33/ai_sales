from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.runtime.db import tenant_transaction
from framework.runtime.p2_models import SequenceCounter


def format_sequence_value(
    *,
    prefix: str,
    suffix: str,
    number: int,
    padding: int,
    use_year: bool,
    year: int | None = None,
) -> str:
    yr = year if year is not None else datetime.now(UTC).year
    num_str = str(number).zfill(max(1, padding))
    if use_year:
        base = f"{prefix}{yr}/{num_str}"
    else:
        base = f"{prefix}{num_str}"
    return f"{base}{suffix}"


class SequenceService:
    """Concurrency-safe atomic per-tenant sequence generator backed by PostgreSQL."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @staticmethod
    def _serialize(row: SequenceCounter) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "code": row.code,
            "name": row.name,
            "prefix": row.prefix,
            "suffix": row.suffix,
            "padding": row.padding,
            "next_number": row.next_number,
            "step": row.step,
            "use_year": row.use_year,
        }

    async def next_code(
        self,
        org_id: UUID,
        code: str,
        *,
        default_prefix: str = "REC/",
        default_name: str = "",
        default_padding: int = 4,
        default_use_year: bool = True,
    ) -> str:
        """Atomically allocate and return the next formatted code inside a FORCE RLS transaction."""
        clean_code = code.strip().lower()
        async with tenant_transaction(org_id, self._sf) as session:
            # Ensure sequence exists atomically without race errors
            await session.execute(
                text(
                    """
                    INSERT INTO core_sequences
                        (id, org_id, code, name, prefix, suffix, padding, next_number, step, use_year)
                    VALUES
                        (gen_random_uuid(), :org_id, :code, :name, :prefix, '', :padding, 1, 1, :use_year)
                    ON CONFLICT (org_id, code) DO NOTHING
                    """
                ),
                {
                    "org_id": str(org_id),
                    "code": clean_code,
                    "name": default_name or clean_code,
                    "prefix": default_prefix,
                    "padding": default_padding,
                    "use_year": default_use_year,
                },
            )
            row = (
                await session.execute(
                    text(
                        """
                        UPDATE core_sequences
                        SET next_number = next_number + step, updated_at = now()
                        WHERE code = :code
                        RETURNING next_number - step AS allocated, prefix, suffix, padding, use_year
                        """
                    ),
                    {"code": clean_code},
                )
            ).mappings().one()

        return format_sequence_value(
            prefix=str(row["prefix"]),
            suffix=str(row["suffix"]),
            number=int(row["allocated"]),
            padding=int(row["padding"]),
            use_year=bool(row["use_year"]),
        )

    async def list_sequences(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(SequenceCounter).order_by(SequenceCounter.code.asc()))
            ).scalars().all()
        return [self._serialize(r) for r in rows]
