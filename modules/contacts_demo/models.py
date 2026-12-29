from __future__ import annotations

from uuid import UUID

from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped

from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin
from framework.security.models import User


class ContactTag(CoreBase, TenantMixin):
    """Many2many tag master table (e.g. VIP, Construction, Enterprise) with FORCE RLS."""

    __tablename__ = "mod_contacts_demo_tags"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_contacts_tag_org_name"),)

    id: Mapped[UUID] = fields.Id()
    name: Mapped[str] = fields.Char(64, required=True, default=None)
    color: Mapped[str] = fields.Selection(
        ("blue", "odoo", "emerald", "orange", "rose", "indigo"),
        default="blue",
        max_length=24,
    )


class ContactTagRel(CoreBase, TenantMixin):
    """Many2many junction table linking contacts <-> tags (with org_id + FORCE RLS)."""

    __tablename__ = "mod_contacts_demo_contact_tags"
    __table_args__ = (UniqueConstraint("contact_id", "tag_id", name="uq_contact_tag_pair"),)

    id: Mapped[UUID] = fields.Id()
    contact_id: Mapped[UUID] = fields.Many2one("mod_contacts_demo_contacts", required=True, ondelete="CASCADE")
    tag_id: Mapped[UUID] = fields.Many2one("mod_contacts_demo_tags", required=True, ondelete="CASCADE")


class ContactActivity(CoreBase, TenantMixin):
    """One2many child lines belonging to a Contact (calls, meetings, quotes) with FORCE RLS."""

    __tablename__ = "mod_contacts_demo_activities"

    id: Mapped[UUID] = fields.Id()
    contact_id: Mapped[UUID] = fields.Many2one("mod_contacts_demo_contacts", required=True, ondelete="CASCADE")
    activity_type: Mapped[str] = fields.Selection(("call", "meeting", "email", "quote"), default="call", max_length=32)
    summary: Mapped[str] = fields.Char(255, required=True, default=None)
    is_done: Mapped[bool] = fields.Boolean(default=False)

    contact: Mapped[Contact] = fields.Many2oneRel(
        "Contact", foreign_keys=[contact_id], back_populates="activity_ids"
    )


class Contact(CoreBase, TenantMixin):
    """
    Odoo-style showcase model demonstrating all 3 relational field types:
    - Many2one:  owner_id / owner -> users.id
    - One2many:  activity_ids     -> mod_contacts_demo_activities
    - Many2many: tag_ids          -> mod_contacts_demo_tags (via mod_contacts_demo_contact_tags)
    """

    __tablename__ = "mod_contacts_demo_contacts"

    id: Mapped[UUID] = fields.Id()
    code: Mapped[str] = fields.Char(64, index=True, default="")
    full_name: Mapped[str] = fields.Char(160, required=True, default=None)
    email: Mapped[str] = fields.Char(255, required=True, default=None, index=True)
    phone: Mapped[str] = fields.Char(64, default="")
    company: Mapped[str] = fields.Char(160, default="")
    stage: Mapped[str] = fields.Selection(("lead", "qualified", "customer"), default="lead")
    notes: Mapped[str] = fields.Text(default="")

    # Many2one -> User (Account Owner)
    owner_id: Mapped[UUID | None] = fields.Many2one("users", required=False, ondelete="SET NULL")
    owner: Mapped[User | None] = fields.Many2oneRel("User", foreign_keys=[owner_id])

    # One2many -> Child Activity Lines
    activity_ids: Mapped[list[ContactActivity]] = fields.One2many(
        "ContactActivity",
        back_populates="contact",
        foreign_keys="[ContactActivity.contact_id]",
    )

    # Many2many -> Contact Tags
    tag_ids: Mapped[list[ContactTag]] = fields.Many2many(
        "ContactTag",
        secondary="mod_contacts_demo_contact_tags",
        primaryjoin="Contact.id == ContactTagRel.contact_id",
        secondaryjoin="ContactTag.id == ContactTagRel.tag_id",
        viewonly=True,
    )
