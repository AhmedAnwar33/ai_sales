from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.db import tenant_transaction
from framework.runtime.sequences import SequenceService
from framework.security.record_scope import RecordScopePolicy
from modules.contacts_demo.models import Contact, ContactActivity, ContactTag, ContactTagRel

_TRACKED_CONTACT_FIELDS: tuple[str, ...] = ("full_name", "email", "phone", "company", "stage", "owner_id")

_DEFAULT_TAGS: tuple[tuple[str, str], ...] = (
    ("VIP", "odoo"),
    ("مقاولات", "blue"),
    ("أولوية عالية", "rose"),
    ("شريك استراتيجي", "emerald"),
)


class ContactsService:
    """Tenant-isolated Contacts service with Many2one (owner), One2many (activities), Many2many (tags)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        event_bus: EventBus | None = None,
        chatter: ChatterService | None = None,
        sequences: SequenceService | None = None,
    ) -> None:
        self._sf = session_factory
        self._bus = event_bus
        self._chatter = chatter
        self._sequences = sequences

    @staticmethod
    def _serialize(row: Contact) -> dict[str, Any]:
        tags = [{"id": str(t.id), "name": t.name, "color": t.color} for t in (row.tag_ids or [])]
        activities = [
            {
                "id": str(a.id),
                "activity_type": a.activity_type,
                "summary": a.summary,
                "is_done": a.is_done,
                "created_at": a.created_at.isoformat(),
            }
            for a in sorted(row.activity_ids or [], key=lambda x: x.created_at, reverse=True)
        ]
        owner_name = row.owner.full_name if row.owner else ""
        return {
            "id": str(row.id),
            "org_id": str(row.org_id),
            "code": row.code or "",
            "full_name": row.full_name,
            "email": row.email,
            "phone": row.phone,
            "company": row.company,
            "stage": row.stage,
            "notes": row.notes,
            "owner_id": str(row.owner_id) if row.owner_id else "",
            "owner_name": owner_name,
            "tags": tags,
            "tag_ids": [t["id"] for t in tags],
            "activities": activities,
            "created_at": row.created_at.isoformat(),
        }

    async def ensure_and_list_tags(self, org_id: UUID) -> list[dict[str, str]]:
        async with tenant_transaction(org_id, self._sf) as session:
            existing = (await session.execute(select(ContactTag).order_by(ContactTag.name.asc()))).scalars().all()
            if not existing:
                for name, color in _DEFAULT_TAGS:
                    session.add(ContactTag(org_id=org_id, name=name, color=color))
                await session.flush()
                existing = (
                    await session.execute(select(ContactTag).order_by(ContactTag.name.asc()))
                ).scalars().all()
            return [{"id": str(t.id), "name": t.name, "color": t.color} for t in existing]

    async def list_contacts(
        self,
        org_id: UUID,
        *,
        search: str = "",
        actor: OrgContext | None = None,
        mine_only: bool = False,
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            stmt = select(Contact).order_by(Contact.created_at.desc())
            if actor is not None:
                stmt = RecordScopePolicy.apply_owner_scope(
                    stmt,
                    Contact.owner_id,
                    actor,
                    include_unassigned=True,
                    force_mine_only=mine_only,
                )
            rows = (await session.execute(stmt)).scalars().all()
        items = [self._serialize(r) for r in rows]
        q = search.strip().lower()
        if q:
            items = [
                item
                for item in items
                if q in item["full_name"].lower()
                or q in item["email"].lower()
                or q in item["company"].lower()
                or q in item["code"].lower()
            ]
        return items

    async def get_contact(self, org_id: UUID, contact_id: UUID) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (await session.execute(select(Contact).where(Contact.id == contact_id))).scalar_one_or_none()
            if row is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
            return self._serialize(row)

    async def _sync_tags(
        self,
        session: AsyncSession,
        *,
        org_id: UUID,
        contact_id: UUID,
        tag_ids: list[UUID] | None,
    ) -> None:
        if tag_ids is None:
            return
        await session.execute(delete(ContactTagRel).where(ContactTagRel.contact_id == contact_id))
        for tid in dict.fromkeys(tag_ids):
            session.add(ContactTagRel(org_id=org_id, contact_id=contact_id, tag_id=tid))
        await session.flush()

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
        owner_id: UUID | None = None,
        tag_ids: list[UUID] | None = None,
    ) -> dict[str, Any]:
        seq_code = ""
        if self._sequences is not None:
            seq_code = await self._sequences.next_code(
                actor.org_id,
                "contacts.contact",
                default_prefix="CNT/",
                default_name="Contacts",
            )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = Contact(
                org_id=actor.org_id,
                code=seq_code,
                full_name=full_name.strip(),
                email=email.strip().lower(),
                phone=phone.strip(),
                company=company.strip(),
                stage=stage.strip() or "lead",
                notes=notes.strip(),
                owner_id=owner_id,
            )
            session.add(rec)
            await session.flush()
            await self._sync_tags(session, org_id=actor.org_id, contact_id=rec.id, tag_ids=tag_ids)
            await session.refresh(rec, attribute_names=["owner", "tag_ids", "activity_ids"])
            payload = self._serialize(rec)

        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="contacts.created",
                    org_id=actor.org_id,
                    payload={
                        "model": "contacts_demo.contact",
                        "record_id": payload["id"],
                        "contact_id": payload["id"],
                        "full_name": payload["full_name"],
                        "email": payload["email"],
                        "stage": payload["stage"],
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload

    async def update_contact(
        self,
        *,
        actor: OrgContext,
        contact_id: UUID,
        full_name: str,
        email: str,
        phone: str = "",
        company: str = "",
        stage: str = "lead",
        notes: str = "",
        owner_id: UUID | None = None,
        tag_ids: list[UUID] | None = None,
    ) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(Contact).where(Contact.id == contact_id))).scalar_one_or_none()
            if rec is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
            old_snapshot = self._serialize(rec)
            rec.full_name = full_name.strip()
            rec.email = email.strip().lower()
            rec.phone = phone.strip()
            rec.company = company.strip()
            rec.stage = stage.strip() or "lead"
            rec.notes = notes.strip()
            rec.owner_id = owner_id
            await session.flush()
            await self._sync_tags(session, org_id=actor.org_id, contact_id=rec.id, tag_ids=tag_ids)
            await session.refresh(rec, attribute_names=["owner", "tag_ids", "activity_ids"])
            payload = self._serialize(rec)

        if self._chatter is not None:
            await self._chatter.track_changes(
                org_id=actor.org_id,
                model_name="contacts_demo.contact",
                record_id=payload["id"],
                old_values=old_snapshot,
                new_values=payload,
                tracked_fields=_TRACKED_CONTACT_FIELDS,
                author_id=actor.user_id,
                author_name=f"User ({actor.role})",
                summary="تم تحديث بيانات جهة الاتصال",
            )
        if self._bus is not None and old_snapshot["stage"] != payload["stage"]:
            await self._bus.publish(
                DomainEvent(
                    name="contacts.stage_changed",
                    org_id=actor.org_id,
                    payload={
                        "model": "contacts_demo.contact",
                        "record_id": payload["id"],
                        "contact_id": payload["id"],
                        "full_name": payload["full_name"],
                        "from_stage": old_snapshot["stage"],
                        "to_stage": payload["stage"],
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload

    async def update_stage(
        self,
        *,
        actor: OrgContext,
        contact_id: UUID,
        stage: str,
    ) -> dict[str, Any]:
        clean_stage = stage.strip().lower()
        if clean_stage not in {"lead", "qualified", "customer"}:
            raise AppError(
                "validation.failed",
                status_code=422,
                params={"fields": [{"field": "stage", "message": "المرحلة غير صالحة / Invalid stage."}]},
            )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(Contact).where(Contact.id == contact_id))).scalar_one_or_none()
            if rec is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
            old_stage = rec.stage
            rec.stage = clean_stage
            await session.flush()
            payload = self._serialize(rec)

        if self._chatter is not None and old_stage != clean_stage:
            await self._chatter.track_changes(
                org_id=actor.org_id,
                model_name="contacts_demo.contact",
                record_id=payload["id"],
                old_values={"stage": old_stage},
                new_values={"stage": clean_stage},
                tracked_fields=("stage",),
                author_id=actor.user_id,
                author_name=f"User ({actor.role})",
                summary="تم تغيير مرحلة جهة الاتصال عبر لوحة الكانبان",
            )
        if self._bus is not None and old_stage != clean_stage:
            await self._bus.publish(
                DomainEvent(
                    name="contacts.stage_changed",
                    org_id=actor.org_id,
                    payload={
                        "model": "contacts_demo.contact",
                        "record_id": payload["id"],
                        "contact_id": payload["id"],
                        "full_name": payload["full_name"],
                        "from_stage": old_stage,
                        "to_stage": clean_stage,
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload

    async def add_activity(
        self,
        *,
        actor: OrgContext,
        contact_id: UUID,
        activity_type: str,
        summary: str,
    ) -> dict[str, Any]:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            exists = (await session.execute(select(Contact.id).where(Contact.id == contact_id))).scalar_one_or_none()
            if exists is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
            act = ContactActivity(
                org_id=actor.org_id,
                contact_id=contact_id,
                activity_type=activity_type.strip() or "call",
                summary=summary.strip(),
                is_done=False,
            )
            session.add(act)
            await session.flush()
            return {
                "id": str(act.id),
                "contact_id": str(contact_id),
                "activity_type": act.activity_type,
                "summary": act.summary,
                "is_done": act.is_done,
                "created_at": act.created_at.isoformat(),
            }

    async def toggle_activity(self, *, actor: OrgContext, contact_id: UUID, activity_id: UUID) -> bool:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            act = (
                await session.execute(
                    select(ContactActivity).where(
                        ContactActivity.id == activity_id,
                        ContactActivity.contact_id == contact_id,
                    )
                )
            ).scalar_one_or_none()
            if act is None:
                raise AppError("contacts.activity_not_found", status_code=404)
            act.is_done = not act.is_done
            return act.is_done

    async def delete_activity(self, *, actor: OrgContext, contact_id: UUID, activity_id: UUID) -> None:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            await session.execute(
                delete(ContactActivity).where(
                    ContactActivity.id == activity_id,
                    ContactActivity.contact_id == contact_id,
                )
            )

    async def delete_contact(self, *, actor: OrgContext, contact_id: UUID) -> None:
        async with tenant_transaction(actor.org_id, self._sf) as session:
            deleted_id = (
                await session.execute(delete(Contact).where(Contact.id == contact_id).returning(Contact.id))
            ).scalar_one_or_none()
            if deleted_id is None:
                raise AppError("contacts.not_found", status_code=404, params={"id": str(contact_id)})
