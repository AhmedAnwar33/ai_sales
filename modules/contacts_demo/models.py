from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Mapped

from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin


class Contact(CoreBase, TenantMixin):
    __tablename__ = "mod_contacts_demo_contacts"

    id: Mapped[UUID] = fields.Id()
    full_name: Mapped[str] = fields.Char(160, required=True, default=None)
    email: Mapped[str] = fields.Char(255, required=True, default=None, index=True)
    phone: Mapped[str] = fields.Char(64, default="")
    company: Mapped[str] = fields.Char(160, default="")
    stage: Mapped[str] = fields.Selection(("lead", "qualified", "customer"), default="lead")
    notes: Mapped[str] = fields.Text(default="")
