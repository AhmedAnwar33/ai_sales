"""Phase 0 core foundation: enable pgcrypto and pgvector extensions.

Revision ID: 0001_phase0_foundation
Revises:
Create Date: 2026-12-29 16:05:00
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001_phase0_foundation"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("core",)
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS "pgcrypto"')
    op.execute('CREATE EXTENSION IF NOT EXISTS "vector"')


def downgrade() -> None:
    # Keep extensions in downgrade to avoid breaking dependent databases
    pass
