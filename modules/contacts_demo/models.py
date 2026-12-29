from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import String, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from framework.runtime.db import CoreBase, TenantMixin


class Contact(CoreBase, TenantMixin):
    __tablename__ = "mod_contacts_demo_contacts"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    phone: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    company: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="lead")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
