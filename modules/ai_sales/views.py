from __future__ import annotations

from framework.kernel.views import (
    ActionButton,
    ChatterLine,
    ChoiceOption,
    ColumnDef,
    Field,
    FieldGroup,
    FormView,
    KanbanView,
    ListView,
    NotebookTab,
    StatButton,
)

AI_SALES_LEAD_FORM_VIEW_ID = "ai_sales.lead_form"
AI_SALES_LEAD_LIST_VIEW_ID = "ai_sales.lead_list"
AI_SALES_LEAD_KANBAN_VIEW_ID = "ai_sales.lead_kanban"
AI_SALES_CAMPAIGN_FORM_VIEW_ID = "ai_sales.campaign_form"
AI_SALES_CAMPAIGN_LIST_VIEW_ID = "ai_sales.campaign_list"

_PIPELINE_STAGES: list[ChoiceOption] = [
    ChoiceOption("scored", "مقيّم", "Scored", icon="ti-chart-bar", color="blue"),
    ChoiceOption("outreach_sent", "تم التواصل", "Outreach Sent", icon="ti-send", color="indigo"),
    ChoiceOption("replied", "ردّ العميل", "Replied", icon="ti-mail-opened", color="orange"),
    ChoiceOption("interested", "فرصة مهتمة", "Interested", icon="ti-flame", color="odoo"),
    ChoiceOption("handed_off", "تم التسليم للمندوب", "Handed Off", icon="ti-circle-check", color="emerald"),
]

_SECTOR_CHOICES: list[ChoiceOption] = [
    ChoiceOption("construction", "المقاولات والتشييد", "Construction"),
    ChoiceOption("real_estate", "التطوير العقاري", "Real Estate"),
    ChoiceOption("manufacturing", "التصنيع", "Manufacturing"),
    ChoiceOption("logistics", "الشحن واللوجستيات", "Logistics"),
    ChoiceOption("car_rental", "تأجير السيارات", "Car Rental"),
    ChoiceOption("healthcare", "الرعاية الصحية", "Healthcare"),
]


def build_lead_form_view() -> FormView:
    """Declarative Odoo 18+ FormView for `ai_sales.SalesLead` with 3-Axis Progressbars, DMs & PDPL Outreach."""
    return FormView(
        id=AI_SALES_LEAD_FORM_VIEW_ID,
        action_id="ai_sales.leads",
        model="ai_sales.lead",
        back_url="/app/ai-sales",
        title_field="company_name",
        title_placeholder="اسم الشركة المستهدفة...",
        title_placeholder_en="Target company name...",
        save_label="حفظ الفرصة",
        save_label_en="Save Lead",
        avatar_fallback="L",
        code_field="code",
        pdf_url_template="/app/ai-sales/{record_id}/pdf",
        action_buttons=[
            ActionButton(
                label="إرسال إلى Odoo 19",
                label_en="Push to Odoo 19",
                action_url_template="/app/ai-sales/{record_id}/push-odoo",
                icon="ti-building-skyscraper",
                style="primary",
            ),
            ActionButton(
                label="إرسال إلى HubSpot",
                label_en="Push to HubSpot",
                action_url_template="/app/ai-sales/{record_id}/push-hubspot",
                icon="ti-brand-hubspot",
                style="secondary",
            ),
            ActionButton(
                label="تسليم للمندوب",
                label_en="Handoff to Rep",
                action_url_template="/app/ai-sales/{record_id}/handoff",
                icon="ti-user-share",
                style="success",
            ),
            ActionButton(
                label="إعادة التقييم AI",
                label_en="AI Rescore",
                action_url_template="/app/ai-sales/{record_id}/rescore",
                icon="ti-refresh",
                style="secondary",
            ),
        ],
        statusbar=Field(
            name="stage",
            label="مرحلة البيع",
            label_en="Sales Stage",
            widget="statusbar",
            choices=list(_PIPELINE_STAGES),
        ),
        stat_buttons=[
            StatButton("التقييم %", "Score %", icon="ti-flame", value_key="total_score"),
            StatButton("أصحاب القرار", "Decision Makers", icon="ti-user-check", count_of="decision_makers"),
            StatButton("التواصل", "Outreach", icon="ti-mail", count_of="outreach_messages"),
        ],
        groups=[
            FieldGroup(
                fields=[
                    Field("domain", label="النطاق (Domain)", label_en="Domain", widget="char", placeholder="company.eg"),
                    Field(
                        "owner_id",
                        label="المندوب المسؤول",
                        label_en="Sales Rep",
                        widget="many2one",
                        options_key="org_users",
                        option_value_key="user_id",
                        option_label_key="full_name",
                    ),
                    Field("sector", label="القطاع", label_en="Sector", widget="selection", choices=list(_SECTOR_CHOICES)),
                    Field("country", label="الدولة", label_en="Country", widget="char"),
                    Field("city", label="المدينة", label_en="City", widget="char"),
                    Field("current_erp", label="النظام الحالي", label_en="Current ERP", widget="char"),
                    Field("company_fit_pct", label="تطابق الشركة (Fit)", label_en="Company Fit", widget="progressbar"),
                    Field("buying_intent_pct", label="نية الشراء (Intent)", label_en="Buying Intent", widget="progressbar"),
                    Field(
                        "contact_confidence_pct",
                        label="ثقة أصحاب القرار",
                        label_en="Contact Confidence",
                        widget="progressbar",
                    ),
                    Field("temperature", label="التصنيف الحراري", label_en="Temperature", widget="badge"),
                    Field("odoo_lead_id", label="معرّف Odoo 19", label_en="Odoo 19 ID", widget="char", readonly=True),
                ]
            )
        ],
        notebook=[
            NotebookTab(
                id="decision_makers",
                label="أصحاب القرار (Entity Resolution)",
                label_en="Decision Makers",
                icon="ti-user-check",
                badge_count_of="decision_makers",
                fields=[
                    Field(
                        name="decision_makers",
                        label="أصحاب القرار",
                        label_en="Decision Makers",
                        widget="one2many_table",
                        columns=[
                            ColumnDef("verification_status", "التحقق", "Verification", widget="badge"),
                            ColumnDef("summary", "صاحب القرار والبريد والثقة", "Decision Maker & Confidence"),
                            ColumnDef("domain_anchored", "مرتبط بالنطاق", "Anchored", widget="boolean_status"),
                        ],
                        add_action_template="/app/ai-sales/{record_id}/decision-makers",
                        add_type_choices=[
                            ChoiceOption("CEO", "الرئيس التنفيذي / CEO", "CEO"),
                            ChoiceOption("CFO", "المدير المالي / CFO", "CFO"),
                            ChoiceOption("Operations Manager", "مدير العمليات", "Operations Manager"),
                            ChoiceOption("Cost Controller", "مراقب التكاليف", "Cost Controller"),
                            ChoiceOption("IT Manager", "مدير تقنية المعلومات", "IT Manager"),
                        ],
                        add_placeholder="الاسم | email@company.eg",
                        add_placeholder_en="Full Name | email@company.eg",
                        add_button_label="إضافة والتحقق",
                        add_button_label_en="Add & Verify",
                        empty_create_hint="احفظ الشركة أولاً لإضافة أصحاب القرار والتحقق منهم.",
                        empty_create_hint_en="Save the lead first to add and verify decision makers.",
                    )
                ],
            ),
            NotebookTab(
                id="outreach",
                label="التواصل والردود (PDPL)",
                label_en="Outreach & Replies (PDPL)",
                icon="ti-send",
                badge_count_of="outreach_messages",
                fields=[
                    Field(
                        name="outreach_messages",
                        label="سجل التواصل",
                        label_en="Outreach Log",
                        widget="one2many_table",
                        columns=[
                            ColumnDef("activity_type", "القناة", "Channel", widget="badge"),
                            ColumnDef("summary", "الرسالة", "Message"),
                            ColumnDef("is_done", "الحالة", "Status", widget="boolean_status"),
                        ],
                        add_action_template="/app/ai-sales/{record_id}/outreach",
                        add_type_choices=[
                            ChoiceOption("email", "بريد إلكتروني / Email", "Email"),
                            ChoiceOption("linkedin", "لينكدإن / LinkedIn", "LinkedIn"),
                            ChoiceOption("whatsapp", "واتساب (يتطلب Opt-in)", "WhatsApp (Opt-in)"),
                        ],
                        add_placeholder="اتركه فارغاً لتوليد رسالة ذكية مبنية على الأدلة أو اكتب رسالتك...",
                        add_placeholder_en="Leave blank for evidence-backed AI draft or write custom copy...",
                        add_button_label="إرسال محمي بـ PDPL",
                        add_button_label_en="Send (PDPL Guarded)",
                        empty_create_hint="احفظ الشركة أولاً لبدء التواصل المحمي بحراس PDPL.",
                        empty_create_hint_en="Save the lead first to start PDPL-guarded outreach.",
                    )
                ],
            ),
            NotebookTab(
                id="notes",
                label="ملاحظات وملخص التسليم",
                label_en="Notes & Handoff",
                icon="ti-notes",
                fields=[
                    Field("notes", label="ملاحظات", label_en="Notes", widget="textarea", rows=4),
                    Field("handoff_summary", label="ملخص التسليم", label_en="Handoff Brief", widget="textarea", rows=3),
                ],
            ),
        ],
        chatter_enabled=True,
        chatter_title="التقييم ثلاثي المحاور (3-Axis)",
        chatter_title_en="3-Axis Score Summary",
        chatter_summary=[
            ChatterLine("التقييم الكلي", "Total Score", value_key="total_score", suffix="%", suffix_en="%"),
            ChatterLine("التصنيف", "Temperature", value_key="temperature"),
            ChatterLine("Odoo 19 CRM", "Odoo 19 CRM", value_key="odoo_lead_id", fallback="—"),
            ChatterLine("المندوب", "Owner", value_key="owner_name", fallback="—"),
        ],
    )


def build_lead_list_view() -> ListView:
    return ListView(
        id=AI_SALES_LEAD_LIST_VIEW_ID,
        action_id="ai_sales.leads",
        model="ai_sales.lead",
        record_url_template="/app/ai-sales/{id}",
        create_url="/app/ai-sales/new",
        filter_field="stage",
        filters=list(_PIPELINE_STAGES),
        group_by_options=[
            ChoiceOption("stage", "المرحلة", "Stage"),
            ChoiceOption("temperature", "التصنيف الحراري", "Temperature"),
            ChoiceOption("sector", "القطاع", "Sector"),
            ChoiceOption("owner_name", "المندوب", "Sales Rep"),
        ],
        supports_favorites=True,
        columns=[
            ColumnDef("code", "الرقم", "Code", widget="badge"),
            ColumnDef("company_name", "الشركة", "Company", widget="link"),
            ColumnDef("domain", "النطاق", "Domain"),
            ColumnDef("temperature", "الحرارة", "Temp", widget="badge"),
            ColumnDef("total_score", "التقييم %", "Score %"),
            ColumnDef("expected_revenue", "القيمة $", "Est. $"),
            ColumnDef("odoo_lead_id", "Odoo 19", "Odoo 19", widget="badge"),
            ColumnDef("owner_name", "المندوب", "Owner"),
            ColumnDef(
                "stage",
                "المرحلة",
                "Stage",
                widget="badge",
                value_map={s.value: s.label for s in _PIPELINE_STAGES},
            ),
        ],
    )


def build_lead_kanban_view() -> KanbanView:
    return KanbanView(
        id=AI_SALES_LEAD_KANBAN_VIEW_ID,
        action_id="ai_sales.leads",
        model="ai_sales.lead",
        group_by_field="stage",
        title_field="company_name",
        subtitle_field="domain",
        meta_field="current_erp",
        owner_field="owner_name",
        tags_field="signal_tags",
        count_field="decision_makers",
        count_icon="ti-user-check",
        record_url_template="/app/ai-sales/{id}",
        create_url="/app/ai-sales/new",
        move_url_template="/app/ai-sales/{id}/move-stage",
        stages=list(_PIPELINE_STAGES),
        draggable=True,
    )


def build_campaign_form_view() -> FormView:
    return FormView(
        id=AI_SALES_CAMPAIGN_FORM_VIEW_ID,
        action_id="ai_sales.campaigns",
        model="ai_sales.campaign",
        back_url="/app/ai-sales-campaigns",
        title_field="name",
        title_placeholder="اسم حملة الاكتشاف (مثلاً: مقاولات مصر Q1)...",
        title_placeholder_en="Discovery campaign name...",
        save_label="إنشاء الحملة وتشغيل الاكتشاف",
        save_label_en="Create & Run Discovery",
        avatar_fallback="I",
        chatter_enabled=False,
        groups=[
            FieldGroup(
                fields=[
                    Field("sector", label="القطاع", label_en="Sector", widget="selection", choices=list(_SECTOR_CHOICES)),
                    Field("country", label="الدولة", label_en="Country", widget="char"),
                    Field("city", label="المدينة", label_en="City", widget="char"),
                ]
            )
        ],
    )


def build_campaign_list_view() -> ListView:
    return ListView(
        id=AI_SALES_CAMPAIGN_LIST_VIEW_ID,
        action_id="ai_sales.campaigns",
        model="ai_sales.campaign",
        record_url_template="/app/ai-sales?view=kanban",
        create_url="/app/ai-sales-campaigns/new",
        supports_favorites=False,
        columns=[
            ColumnDef("code", "الرقم", "Code", widget="badge"),
            ColumnDef("name", "الحملة", "Campaign", widget="link"),
            ColumnDef("sector", "القطاع", "Sector", widget="badge"),
            ColumnDef("country", "الدولة", "Country"),
            ColumnDef("city", "المدينة", "City"),
        ],
    )
