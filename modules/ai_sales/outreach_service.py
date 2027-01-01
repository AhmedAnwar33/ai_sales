"""Steps 7–10 Outreach, Guardrails, Inbound Replies, RFC 8058 Unsubscribe & Human Handoff mixin."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

import structlog
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.config import get_settings
from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService
from modules.ai_sales.adapters import Email1to1Dispatcher, LinkedInAssistedAdapter, WhatsAppOptInAdapter
from modules.ai_sales.engine import (
    check_channel_compliance,
    classify_inbound_reply,
    lint_outreach_copy,
)
from modules.ai_sales.models import OutreachMessage, SalesLead, SalesPDPLRecord
from modules.ai_sales.providers import check_business_hours_window, compute_effective_daily_cap
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.ai_sales.unsubscribe import make_unsubscribe_token, verify_unsubscribe_token

logger = structlog.get_logger(__name__)


class _OutreachDraftSchema(BaseModel):
    subject: str = Field(min_length=4, max_length=180)
    body: str = Field(min_length=20, max_length=2500)


_SECTOR_AR_LABELS: dict[str, str] = {
    "construction": "المقاولات والإنشاءات",
    "real_estate": "التطوير العقاري",
    "healthcare": "الرعاية الصحية",
    "manufacturing": "التصنيع والإنتاج",
    "logistics": "اللوجستيات والشحن",
    "retail": "التجزئة والتجارة",
    "car_rental": "تأجير وإدارة الأساطيل",
}


class AISalesOutreachMixin:
    """Mixin providing PDPL-guarded outreach drafting/sending, reply classification, unsubscribe & handoff."""

    _sf: async_sessionmaker[AsyncSession]
    _bus: EventBus | None
    _chatter: ChatterService | None
    _agent_runtime: DurableAgentRuntime | None
    _auth_service: AuthService | None
    _llm_gateway: LiteLLMGateway | None
    _rag_service: HybridRAGService | None
    _smtp_factory: Callable[[str, int], Any] | None
    _http_transport: Any | None

    if TYPE_CHECKING:
        async def get_lead(self, org_id: UUID, lead_id: UUID) -> dict[str, Any]: ...
        @classmethod
        def _serialize_lead(cls, row: SalesLead) -> dict[str, Any]: ...
        @staticmethod
        def _serialize_outreach(msg: OutreachMessage) -> dict[str, Any]: ...

    @staticmethod
    def _prior_outbound_emails(lead: dict[str, Any]) -> list[dict[str, Any]]:
        outbound = [
            m
            for m in lead.get("outreach_messages", [])
            if m.get("direction") == "outbound"
            and m.get("channel") == "email"
            and m.get("status") in {"sent", "dry_run_logged"}
        ]
        return sorted(outbound, key=lambda m: str(m.get("created_at") or ""))

    async def _is_pdpl_registry_suppressed(self, *, org_id: UUID, lead: dict[str, Any], channel: str) -> bool:
        identifiers: set[str] = set()
        for dm in lead.get("decision_makers", []):
            email = str(dm.get("official_email") or "").strip().lower()
            phone = str(dm.get("phone") or "").strip().lower()
            if email:
                identifiers.add(email)
            if phone:
                identifiers.add(phone)
        if lead.get("domain"):
            identifiers.add(f"contact@{str(lead['domain']).strip().lower()}")
        if not identifiers:
            return False
        async with tenant_transaction(org_id, self._sf) as session:
            hit = (
                await session.execute(
                    select(SalesPDPLRecord.id)
                    .where(
                        func.lower(SalesPDPLRecord.contact_identifier).in_(identifiers),
                        SalesPDPLRecord.status == "suppressed",
                        SalesPDPLRecord.channel.in_((channel, "email")),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
        return hit is not None

    async def _draft_outreach_copy(
        self,
        *,
        actor: OrgContext,
        lead: dict[str, Any],
        evidence_refs: list[str],
        subject: str,
        body: str,
        secrets: dict[str, str],
        step_number: int = 1,
        step_angle: str = "",
    ) -> tuple[str, str, str, int, float]:
        if subject.strip() and body.strip():
            return subject.strip(), body.strip(), "manual", 0, 0.0

        prior_emails = self._prior_outbound_emails(lead)
        is_followup = step_number > 1 or bool(prior_emails)
        prior_subject = str(prior_emails[0].get("subject") or "").strip() if prior_emails else ""

        rag_snippets: list[str] = []
        if self._rag_service is not None:
            try:
                hits = await self._rag_service.hybrid_search(
                    org_id=actor.org_id,
                    role=actor.role,
                    query=f"{lead['sector']} {lead['company_name']} {lead['current_erp']}",
                    limit=2,
                    is_superadmin=actor.is_superadmin,
                )
                rag_snippets = [str(h.get("content") or "")[:240] for h in hits if h.get("content")]
            except Exception as exc:  # noqa: BLE001
                logger.warning("outreach_rag_lookup_failed", lead_id=str(lead.get("id")), error=str(exc))
                rag_snippets = []

        vault_gemini_key = (secrets.get("gemini_api_key") or "").strip()
        can_call_llm = self._llm_gateway is not None and self._llm_gateway.has_api_key(
            "fast", api_key=vault_gemini_key
        )
        if can_call_llm and self._llm_gateway is not None:
            try:
                rag_ctx = "\n".join(f"- {s}" for s in rag_snippets) if rag_snippets else "لا توجد مستندات إضافية."
                if is_followup:
                    prompt = (
                        f"اكتب رسالة متابعة B2B عربية مختصرة ولطيفة (الخطوة رقم {step_number}، الزاوية: {step_angle or 'متابعة عملية'}، "
                        f"من 35 إلى 85 كلمة بدون تكرار المقدمة الأولى أو روابط URL) لشركة {lead['company_name']} في قطاع {lead['sector']}.\n"
                        f"الموضوع السابق: {prior_subject or 'تطوير النظام المالي والتشغيلي'}.\n"
                        f"سياق شركتنا المعتمد (RAG):\n{rag_ctx}"
                    )
                else:
                    prompt = (
                        f"اكتب رسالة تواصل B2B عربية احترافية ومختصرة (50 إلى 110 كلمة، بدون أي روابط URL) "
                        f"إلى شركة {lead['company_name']} في قطاع {lead['sector']} ({lead['country']}).\n"
                        f"النظام الحالي: {lead['current_erp'] or 'الأنظمة التقليدية'}.\n"
                        f"الإشارات المرصودة: {', '.join(evidence_refs) or 'توسع ونمو'}.\n"
                        f"سياق شركتنا المعتمد (RAG):\n{rag_ctx}"
                    )
                draft, usage_meta = await self._llm_gateway.complete_structured(
                    [{"role": "user", "content": prompt}],
                    _OutreachDraftSchema,
                    org_id=actor.org_id,
                    model_alias="fast",
                    max_retries=1,
                    api_key=vault_gemini_key,
                )
                tokens = int(usage_meta.get("total_tokens") or 0)
                cost = float(usage_meta.get("estimated_cost_usd") or 0.0)
                cand_subj = subject.strip() or (
                    (prior_subject if prior_subject.lower().startswith("re:") else f"Re: {prior_subject}")
                    if is_followup and prior_subject
                    else draft.subject.strip()
                )
                cand_body = body.strip() or draft.body.strip()
                if not lint_outreach_copy(cand_body, evidence_refs=evidence_refs, is_first_touch=not is_followup):
                    return cand_subj, cand_body, "litellm_rag", tokens, cost
            except Exception as exc:  # noqa: BLE001
                logger.warning("outreach_llm_draft_fallback", lead_id=str(lead.get("id")), error=str(exc))
        elif self._llm_gateway is not None:
            logger.debug("outreach_llm_draft_skipped_no_key", lead_id=str(lead.get("id")))

        sector_label = _SECTOR_AR_LABELS.get(str(lead.get("sector") or "").lower(), str(lead.get("sector") or "الأعمال"))
        rag_note = f" بناءً على خبراتنا الموثّقة ({rag_snippets[0][:90].strip()})." if rag_snippets else ""
        if is_followup:
            reply_subj = (
                (prior_subject if prior_subject.lower().startswith("re:") else f"Re: {prior_subject}")
                if prior_subject
                else f"متابعة سريعة مع فريق {lead['company_name']}"
            )
            final_subject = subject.strip() or reply_subj
            if step_number >= 3 or step_angle == "polite_breakup":
                final_body = body.strip() or (
                    f"مرحباً فريق {lead['company_name']}، أقدّر انشغالكم تماماً ولن أزعجكم برسائل متكررة. "
                    f"في حال كان تطوير الأنظمة المالية والتشغيلية لقطاع {sector_label} ضمن أولوياتكم القادمة، "
                    f"يسعدني الرد في أي وقت مناسب لترتيب جلسة سريعة."
                )
            else:
                final_body = body.strip() or (
                    f"أهلاً مجدداً فريق {lead['company_name']}، أتابع رسالتي السابقة بخصوص رفع كفاءة العمليات والتقارير "
                    f"في قطاع {sector_label}{rag_note} ساعدنا شركات مشابهة في تقليل وقت المراجعة المالية بشكل ملموس؛ "
                    f"هل يناسبكم عشر دقائق هذا الأسبوع لاستعراض مثال عملي؟"
                )
            return final_subject, final_body, "followup_template", 0, 0.0

        final_subject = subject.strip() or f"تحسين الكفاءة التشغيلية والربط المالي في {lead['company_name']}"
        final_body = body.strip() or (
            f"مرحباً فريق {lead['company_name']}، لاحظنا نمو أعمالكم في قطاع {sector_label} "
            f"واعتمادكم الحالي على {lead['current_erp'] or 'الأنظمة التقليدية'}. "
            f"نساعد الشركات في قطاع {sector_label} على توحيد العمليات والتقارير المالية والتنفيذية بدقة وسرعة عالية{rag_note} "
            f"هل يناسبكم اجتماع قصير لمدة عشر دقائق هذا الأسبوع لاستعراض نموذج عملي مناسب لشركتكم؟"
        )
        return final_subject, final_body, "sector_template", 0, 0.0

    async def _enforce_email_guardrails(
        self,
        *,
        actor: OrgContext,
        tenant_cfg: dict[str, Any],
        now_utc: datetime | None,
        effective_dry_run: bool | None = None,
    ) -> None:
        warmup_started_raw = str(tenant_cfg.get("warmup_started_at") or "").strip()
        warmup_started: datetime | None = None
        if warmup_started_raw:
            try:
                warmup_started = datetime.fromisoformat(warmup_started_raw)
            except ValueError:
                warmup_started = None
        daily_cap = compute_effective_daily_cap(
            base_cap=int(tenant_cfg.get("daily_email_cap") or 20),
            warmup_daily_increment=int(tenant_cfg.get("warmup_daily_increment") or 0),
            warmup_started_at=warmup_started,
            now_utc=now_utc,
        )
        day_start = (now_utc or datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0)
        async with tenant_transaction(actor.org_id, self._sf) as session:
            sent_today = int(
                (
                    await session.execute(
                        select(func.count(OutreachMessage.id)).where(
                            OutreachMessage.direction == "outbound",
                            OutreachMessage.channel == "email",
                            OutreachMessage.status.in_(("sent", "dry_run_logged")),
                            OutreachMessage.created_at >= day_start,
                        )
                    )
                ).scalar_one()
                or 0
            )
        if sent_today >= daily_cap:
            raise AppError(
                "ai_sales.daily_email_cap_reached",
                status_code=429,
                params={"cap": daily_cap, "sent_today": sent_today},
            )

        is_dry_run = bool(tenant_cfg.get("email_dry_run", True)) if effective_dry_run is None else effective_dry_run
        if not is_dry_run:
            ok_win, reason = check_business_hours_window(
                now_utc,
                tz_name=str(tenant_cfg.get("timezone_name") or "Africa/Cairo"),
                start_hour=int(tenant_cfg.get("sending_start_hour") or 9),
                end_hour=int(tenant_cfg.get("sending_end_hour") or 17),
            )
            if not ok_win:
                raise AppError(
                    "ai_sales.outside_business_hours",
                    status_code=422,
                    params={"detail": reason},
                )

    async def _dispatch_outreach_channel(
        self,
        *,
        channel: str,
        lead: dict[str, Any],
        subject: str,
        body: str,
        tenant_cfg: dict[str, Any],
        secrets: dict[str, str],
        effective_dry_run: bool | None = None,
    ) -> dict[str, Any]:
        if channel == "email":
            recipient = next(
                (str(dm.get("official_email") or "").strip() for dm in lead["decision_makers"] if "@" in str(dm.get("official_email") or "")),
                f"contact@{lead['domain']}" if lead.get("domain") else "",
            )
            is_dry_run = bool(tenant_cfg.get("email_dry_run", True)) if effective_dry_run is None else effective_dry_run
            if not is_dry_run and not recipient:
                raise AppError("ai_sales.missing_recipient_email", status_code=422)
            dispatcher = Email1to1Dispatcher(
                smtp_host=str(secrets.get("smtp_host") or ""),
                smtp_port=int(tenant_cfg.get("smtp_port") or 587),
                smtp_user=str(secrets.get("smtp_user") or ""),
                smtp_password=str(secrets.get("smtp_password") or ""),
                from_email=str(secrets.get("smtp_from_email") or "sales@example.local"),
                dry_run=is_dry_run,
                smtp_factory=self._smtp_factory,
            )
            cfg = get_settings()
            unsub_tok = make_unsubscribe_token(
                org_id=UUID(str(lead["org_id"])),
                lead_id=UUID(str(lead["id"])),
                email=recipient or "dry-run@example.local",
                secret=cfg.jwt_secret,
            )
            base_url = str((tenant_cfg.get("company_profile") or {}).get("public_base_url") or "").rstrip("/")
            if not base_url:
                base_url = f"http://{cfg.app_host}:{cfg.app_port}"
            unsub_url = f"{base_url}/public/ai-sales/unsubscribe/{unsub_tok}"
            prior_msg_ids = [
                str(m.get("provider_message_id") or "").strip()
                for m in self._prior_outbound_emails(lead)
                if str(m.get("provider_message_id") or "").strip().startswith("<")
            ]
            in_reply_to = prior_msg_ids[-1] if prior_msg_ids else ""
            references = " ".join(prior_msg_ids) if prior_msg_ids else ""
            return await dispatcher.send(
                to_email=recipient or "dry-run@example.local",
                subject=subject,
                body_text=body,
                unsubscribe_url=unsub_url,
                in_reply_to=in_reply_to,
                references=references,
            )
        if channel == "linkedin":
            return await LinkedInAssistedAdapter().send(to_profile=str(lead.get("domain") or ""), body_text=body)
        if channel == "whatsapp":
            has_optin = any(dm.get("whatsapp_opt_in") for dm in lead["decision_makers"])
            phone = next(
                (str(dm.get("phone") or "").strip() for dm in lead["decision_makers"] if dm.get("phone")),
                "",
            )
            return await WhatsAppOptInAdapter(
                access_token=str(secrets.get("whatsapp_token") or ""),
                phone_number_id=str(secrets.get("whatsapp_phone_number_id") or ""),
                transport=self._http_transport,
            ).send(
                phone=phone,
                body_text=body,
                consent_verified=has_optin,
            )
        return {"status": "dry_run_logged", "channel": channel}

    async def send_outreach(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        channel: str = "email",
        subject: str = "",
        body: str = "",
        now_utc: datetime | None = None,
        step_number: int = 1,
        step_angle: str = "",
        dry_run_override: bool | None = None,
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        has_wa_optin = any(dm.get("whatsapp_opt_in") for dm in lead["decision_makers"])
        compliance_errors = check_channel_compliance(
            channel=channel, suppressed=lead["suppressed"], whatsapp_opt_in=has_wa_optin
        )
        if not compliance_errors and await self._is_pdpl_registry_suppressed(
            org_id=actor.org_id, lead=lead, channel=channel
        ):
            compliance_errors.append("pdpl_registry_suppressed")
        if compliance_errors:
            raise AppError(
                "ai_sales.pdpl_blocked",
                status_code=422,
                params={"fields": [{"field": "channel", "message": ", ".join(compliance_errors)}]},
            )

        settings_svc = AISalesSettingsService(self._sf)
        tenant_cfg = await settings_svc.get_settings(actor.org_id, self._auth_service)
        secrets = await settings_svc.load_provider_secrets(actor.org_id, self._auth_service)
        effective_dry_run = (
            bool(tenant_cfg.get("email_dry_run", True)) or bool(dry_run_override)
            if dry_run_override is not None
            else bool(tenant_cfg.get("email_dry_run", True))
        )

        if channel == "email":
            await self._enforce_email_guardrails(
                actor=actor,
                tenant_cfg=tenant_cfg,
                now_utc=now_utc,
                effective_dry_run=effective_dry_run,
            )

        evidence_refs = [str(s.get("code")) for s in lead["signals"]]
        final_subject, final_body, draft_source, llm_tokens, llm_cost = await self._draft_outreach_copy(
            actor=actor,
            lead=lead,
            evidence_refs=evidence_refs,
            subject=subject,
            body=body,
            secrets=secrets,
            step_number=step_number,
            step_angle=step_angle,
        )
        linter_errors = lint_outreach_copy(
            final_body,
            evidence_refs=evidence_refs,
            is_first_touch=(step_number <= 1),
        )
        if linter_errors:
            raise AppError(
                "ai_sales.copy_linter_failed",
                status_code=422,
                params={"fields": [{"field": "body", "message": ", ".join(linter_errors)}]},
            )

        dispatch_error: Exception | None = None
        dispatch_res: dict[str, Any] = {}
        try:
            dispatch_res = await self._dispatch_outreach_channel(
                channel=channel,
                lead=lead,
                subject=final_subject,
                body=final_body,
                tenant_cfg=tenant_cfg,
                secrets=secrets,
                effective_dry_run=effective_dry_run,
            )
            persisted_status = str(dispatch_res.get("status") or "dry_run_logged")
        except AppError:
            raise
        except Exception as exc:
            logger.warning("outreach_dispatch_failed", lead_id=str(lead_id), channel=channel, error=str(exc))
            dispatch_error = exc
            persisted_status = "failed"

        provider_msg_id = str(
            dispatch_res.get("message_id") or dispatch_res.get("provider_message_id") or ""
        ).strip()[:255]
        lead_campaign_id = UUID(str(lead["campaign_id"])) if lead.get("campaign_id") else None

        async with tenant_transaction(actor.org_id, self._sf) as session:
            msg = OutreachMessage(
                org_id=actor.org_id,
                lead_id=lead_id,
                campaign_id=lead_campaign_id,
                direction="outbound",
                channel=channel,
                subject=final_subject,
                body=final_body,
                status=persisted_status,
                provider_message_id=provider_msg_id,
                step_number=max(1, int(step_number)),
                llm_tokens_used=max(0, int(llm_tokens)),
                estimated_cost_usd=Decimal(f"{max(0.0, float(llm_cost)):.6f}"),
                evidence_refs_json=evidence_refs,
                linter_errors_json=[str(dispatch_error)] if dispatch_error else [],
            )
            session.add(msg)
            if persisted_status in {"sent", "dry_run_logged"}:
                lead_row = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
                if persisted_status == "sent" and lead_row.stage in {"discovered", "enriched", "scored", "interested"}:
                    has_inbound = any(
                        m.get("direction") == "inbound" and m.get("status") == "replied"
                        for m in lead.get("outreach_messages", [])
                    )
                    if not has_inbound:
                        lead_row.stage = "outreach_sent"
            await session.flush()
            out = self._serialize_outreach(msg)
            out["draft_source"] = draft_source
            if dispatch_res.get("in_reply_to"):
                out["in_reply_to"] = str(dispatch_res["in_reply_to"])
            if dispatch_res.get("references"):
                out["references"] = str(dispatch_res["references"])

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                body=f"Outreach ({channel}) -> {persisted_status} [{draft_source}] — Evidence: {', '.join(evidence_refs)}",
                message_type="ai_note",
                author_id=actor.user_id,
                author_name="AI Sales Outreach",
            )
        if dispatch_error is not None:
            raise AppError(
                "ai_sales.smtp_send_failed",
                status_code=502,
                params={"detail": str(dispatch_error), "message_id": out["id"]},
            ) from dispatch_error
        return out

    async def process_inbound_reply(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        body: str,
        channel: str = "email",
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        cls_res = classify_inbound_reply(body, estimated_employees=lead["estimated_employees"])
        intent = cls_res["intent"]
        hitl_thread_id = ""

        if cls_res["requires_hitl"] and self._agent_runtime is not None:
            run = await self._agent_runtime.start_run(
                org_id=actor.org_id,
                user_id=actor.user_id,
                graph_name="ai_sales_reply_hitl",
                payload={"lead_id": str(lead_id), "company_name": lead["company_name"], "intent": intent, "reply": body},
            )
            hitl_thread_id = run["thread_id"]

        msg_status = "suppressed" if intent == "suppression" else ("blocked" if intent == "prompt_injection" else "replied")
        lead_campaign_id = UUID(str(lead["campaign_id"])) if lead.get("campaign_id") else None
        async with tenant_transaction(actor.org_id, self._sf) as session:
            msg = OutreachMessage(
                org_id=actor.org_id,
                lead_id=lead_id,
                campaign_id=lead_campaign_id,
                direction="inbound",
                channel=channel,
                subject=f"Inbound Reply ({intent})",
                body=body.strip(),
                status=msg_status,
                hitl_thread_id=hitl_thread_id,
            )
            session.add(msg)
            lead_row = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            if intent == "suppression":
                lead_row.suppressed = True
                lead_row.suppression_reason = cls_res["reason"]
                lead_row.stage = "disqualified"
                lead_row.temperature = "disqualified"
            elif intent == "positive_interest":
                lead_row.stage = "interested"
                lead_row.temperature = "hot"
            elif intent != "prompt_injection":
                lead_row.stage = "replied"
            await session.flush()
            out = self._serialize_outreach(msg)

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                body=f"Inbound reply classified as '{intent}' ({cls_res['reason']})" + (f" | HITL: {hitl_thread_id}" if hitl_thread_id else ""),
                message_type="ai_note",
                author_name="AI Reply Classifier",
            )
        if self._bus is not None and intent == "positive_interest":
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.lead_interested",
                    org_id=actor.org_id,
                    payload={"model": "ai_sales.lead", "record_id": str(lead_id), "company_name": lead["company_name"]},
                )
            )
        return {"message": out, "classification": cls_res, "hitl_thread_id": hitl_thread_id}

    async def process_one_click_unsubscribe(self, token: str, *, secret: str | None = None) -> dict[str, Any]:
        """Verify RFC 8058 token and immediately enforce PDPL suppression on the lead & contact."""
        active_secret = secret or get_settings().jwt_secret
        org_id, lead_id, email_addr = verify_unsubscribe_token(token, secret=active_secret)
        company_name = ""
        async with tenant_transaction(org_id, self._sf) as session:
            lead = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one_or_none()
            if lead is not None:
                company_name = lead.company_name
                lead.suppressed = True
                lead.suppression_reason = "unsubscribe_one_click"
                lead.stage = "disqualified"
            if email_addr:
                existing = (
                    await session.execute(
                        select(SalesPDPLRecord)
                        .where(SalesPDPLRecord.contact_identifier == email_addr, SalesPDPLRecord.channel == "email")
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        SalesPDPLRecord(
                            org_id=org_id,
                            contact_identifier=email_addr,
                            channel="email",
                            status="suppressed",
                            reason="RFC 8058 one-click unsubscribe",
                        )
                    )
                else:
                    existing.status = "suppressed"
                    existing.reason = "RFC 8058 one-click unsubscribe"

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=org_id,
                model_name="ai_sales.lead",
                record_id=str(lead_id),
                author_id=None,
                author_name="PDPL Guard (RFC 8058)",
                body=f"One-click unsubscribe honored for {email_addr}; lead suppressed permanently.",
                message_type="ai_note",
            )
        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.unsubscribe_one_click",
                    org_id=org_id,
                    payload={"lead_id": str(lead_id), "email": email_addr, "company_name": company_name},
                )
            )
        return {"unsubscribed": True, "lead_id": str(lead_id), "email": email_addr, "company_name": company_name}

    async def handoff_to_human(
        self,
        *,
        actor: OrgContext,
        lead_id: UUID,
        owner_id: UUID | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        lead = await self.get_lead(actor.org_id, lead_id)
        if lead["suppressed"]:
            raise AppError("ai_sales.cannot_handoff_suppressed", status_code=422)

        dm_names = ", ".join(f"{d['full_name']} ({d['job_title']})" for d in lead["decision_makers"]) or "None"
        brief = summary.strip() or (
            f"Opportunity Handoff — {lead['code']} | {lead['company_name']} "
            f"(Score: {lead['total_score']}% | Fit: {lead['company_fit_pct']}% | Intent: {lead['buying_intent_pct']}% | "
            f"Contact: {lead['contact_confidence_pct']}%) | Decision Makers: {dm_names}"
        )
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            rec.stage = "handed_off"
            rec.handoff_summary = brief
            if owner_id is not None:
                rec.owner_id = owner_id
            elif rec.owner_id is None:
                rec.owner_id = actor.user_id
            await session.flush()
            await session.refresh(rec, attribute_names=["owner", "decision_maker_ids", "outreach_ids"])
            payload = self._serialize_lead(rec)

        if payload.get("campaign_id"):
            from modules.ai_sales.models import SalesWorkflowRun

            async with tenant_transaction(actor.org_id, self._sf) as session:
                run = (
                    await session.execute(
                        select(SalesWorkflowRun)
                        .where(SalesWorkflowRun.campaign_id == UUID(str(payload["campaign_id"])))
                        .order_by(SalesWorkflowRun.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if run is not None:
                    run.handed_off_count = int(run.handed_off_count or 0) + 1
                    steps = [dict(s) for s in (run.steps_json or [])]
                    for st in steps:
                        if int(st.get("stage_number") or 0) == 8:
                            st["items_in"] = max(int(st.get("items_in") or 0), run.handed_off_count)
                            st["items_out"] = run.handed_off_count
                            st["status"] = "completed"
                    run.steps_json = steps
                    run.current_stage = 8
                    await session.flush()

        if self._chatter is not None:
            await self._chatter.post_message(
                org_id=actor.org_id,
                model_name="ai_sales.lead",
                record_id=payload["id"],
                body=brief,
                message_type="ai_note",
                author_id=actor.user_id,
                author_name="AI Opportunity Handoff",
            )
        if self._bus is not None:
            await self._bus.publish(
                DomainEvent(
                    name="ai_sales.opportunity_handed_off",
                    org_id=actor.org_id,
                    payload={
                        "model": "ai_sales.lead",
                        "record_id": payload["id"],
                        "lead_id": payload["id"],
                        "company_name": payload["company_name"],
                        "owner_id": payload["owner_id"],
                        "total_score": payload["total_score"],
                        "actor_id": str(actor.user_id),
                    },
                )
            )
        return payload
