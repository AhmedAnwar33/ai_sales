from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.db import tenant_transaction
from modules.contacts_demo.models import Contact


class ContactsService:
    """Tenant-isolated Contacts service running strictly under PostgreSQL FORCE RLS."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        event_bus: EventBus | None = None,
    ) -> None:
        self._sf = session_factory
        self._bus = event_bus

    @staticmethod
    def _serialize(row: Contact) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "org_id": str(row.org_id),
            "full_name": row.full_name,
            "email": row.email,
            "phone": row.phone,
            "company": row.company,
            "stage": row.stage,
            "notes": row.notes,
            "created_at": row.created_at.isoformat(),
        }

    async def list_contacts(self, org_id: UUID, *, search: str = "") -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(Contact).order_by(Contact.created_at.desc()))
            ).scalars().all()
        items = [self._serialize(r) for r in rows]
        q = search.strip().lower()
        if q:
            items = [
                item
                for item in items
                if q in item["full_name"].lower()
                or q in item["email"].lower()
                or q in item["company"].lower()
            ]
        return items

    async def get_contact(self, org_id: UUID, contact_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (await session.execute(select(Contact).where(Contact.id == contact_id))).scalar_one_or_none()
            if row is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
            return self._serialize(row)

    async def create_contact(
        self,
        *,
        actor: OrgContext,
        full_name: str,
        email: str,
        phone: str = "",
        company: str = "",
        stage: str = "lead",
        notes: str = "",
    ) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = Contact(
                org_id=actor.org_id,
                full_name=full_name.strip(),
                email=email.strip().lower(),
                phone=phone.strip(),
                company=company.strip(),
                stage=stage.strip() or "lead",
                notes=notes.strip(),
            )
            session.add(rec)
            await session.flush()
            payload = self._serialize(rec)

        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="contacts.created",
                    org_id=actor.org_id,
                    payload={
                        "contact_id": payload["id"],
                        "email": payload["email"],
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload

    async def delete_contact(self, *, actor: OrgContext, contact_id: UUID) -> None:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            deleted_id = (
                await session.execute(delete(Contact).where(Contact.id == contact_id).returning(Contact.id))
            ).scalar_one_or_none()
            if deleted_id is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
