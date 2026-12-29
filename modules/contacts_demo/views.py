from __future__ import annotations

from framework.kernel.views import (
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

CONTACT_FORM_VIEW_ID = "contacts_demo.contact_form"
CONTACT_LIST_VIEW_ID = "contacts_demo.contact_list"
CONTACT_KANBAN_VIEW_ID = "contacts_demo.contact_kanban"

_STAGE_CHOICES: list[ChoiceOption] = [
    ChoiceOption("lead", "عميل محتمل", "Lead", icon="ti-sparkles", color="blue"),
    ChoiceOption("qualified", "مؤهل", "Qualified", icon="ti-target-arrow", color="odoo"),
    ChoiceOption("customer", "عميل فعلي", "Customer", icon="ti-circle-check", color="emerald"),
]


def build_contact_form_view() -> FormView:
    """
    Declarative Python Odoo 18+ FormView for `contacts_demo.Contact`.

    Replaces ~260 lines of hand-written HTML/XML with typed Python + WidgetRegistry.
    Any other module can extend this view via `extend_views(registry)` using
    `view.insert_after("email", ...)` or `view.add_tab(...)` — zero XPath!
    """
    return FormView(
        id=CONTACT_FORM_VIEW_ID,
        action_id="contacts_demo.contacts",
        model="contacts_demo.contact",
        back_url="/app/contacts",
        title_field="full_name",
        title_placeholder="الاسم الكامل...",
        title_placeholder_en="Full Name...",
        save_label="حفظ جهة الاتصال",
        save_label_en="Save Contact",
        avatar_fallback="C",
        statusbar=Field(
            name="stage",
            label="المرحلة",
            label_en="Stage",
            widget="statusbar",
            choices=[
                ChoiceOption("lead", "عميل محتمل", "Lead", icon="ti-sparkles"),
                ChoiceOption("qualified", "مؤهل", "Qualified", icon="ti-target-arrow"),
                ChoiceOption("customer", "عميل فعلي", "Customer", icon="ti-circle-check"),
            ],
        ),
        header_widgets=[
            Field(
                name="tag_ids",
                label="الوسوم (Many2many)",
                label_en="Tags (Many2many)",
                widget="many2many_tags",
                options_key="all_tags",
                option_value_key="id",
                option_label_key="name",
            ),
        ],
        stat_buttons=[
            StatButton("One2many", "One2many", icon="ti-checklist", count_of="activities"),
            StatButton("Many2many", "Many2many", icon="ti-tags", count_of="tags"),
        ],
        groups=[
            FieldGroup(
                fields=[
                    Field(
                        name="email",
                        label="البريد الإلكتروني",
                        label_en="Email",
                        widget="email",
                        required=True,
                        autocomplete="email",
                    ),
                    Field(
                        name="owner_id",
                        label="مسؤول المبيعات (Many2one)",
                        label_en="Sales Owner (Many2one)",
                        widget="many2one",
                        options_key="org_users",
                        option_value_key="user_id",
                        option_label_key="full_name",
                    ),
                    Field(
                        name="phone",
                        label="الهاتف",
                        label_en="Phone",
                        widget="phone",
                        autocomplete="tel",
                    ),
                    Field(
                        name="company",
                        label="الشركة",
                        label_en="Company",
                        widget="char",
                        autocomplete="organization",
                    ),
                ]
            )
        ],
        notebook=[
            NotebookTab(
                id="activities",
                label="الأنشطة والمهام (One2many)",
                label_en="Activities (One2many)",
                icon="ti-checklist",
                badge_count_of="activities",
                fields=[
                    Field(
                        name="activities",
                        label="الأنشطة والمهام",
                        label_en="Activities",
                        widget="one2many_table",
                        columns=[
                            ColumnDef(
                                "activity_type",
                                "النوع",
                                "Type",
                                widget="badge",
                                value_map={
                                    "call": "مكالمة",
                                    "meeting": "اجتماع",
                                    "email": "بريد",
                                    "quote": "عرض سعر",
                                },
                            ),
                            ColumnDef("summary", "الملخص", "Summary"),
                            ColumnDef("is_done", "الحالة", "Status", widget="boolean_status"),
                        ],
                        add_action_template="/app/contacts/{record_id}/activities",
                        toggle_action_template="/app/contacts/{record_id}/activities/{item_id}/toggle",
                        delete_action_template="/app/contacts/{record_id}/activities/{item_id}/delete",
                        add_type_choices=[
                            ChoiceOption("call", "مكالمة", "Call"),
                            ChoiceOption("meeting", "اجتماع", "Meeting"),
                            ChoiceOption("email", "بريد إلكتروني", "Email"),
                            ChoiceOption("quote", "عرض سعر", "Quote"),
                        ],
                        add_placeholder="ملخص المكالمة أو الاجتماع...",
                        add_placeholder_en="Call or meeting summary...",
                        add_button_label="إضافة نشاط",
                        add_button_label_en="Add Activity",
                        empty_create_hint="احفظ جهة الاتصال أولاً لتتمكن من إضافة الأنشطة والمهام المرتبطة بها (One2many).",
                        empty_create_hint_en="Save the contact first to add linked One2many activities.",
                    ),
                ],
            ),
            NotebookTab(
                id="notes",
                label="ملاحظات داخلية",
                label_en="Internal Notes",
                icon="ti-notes",
                fields=[
                    Field(
                        name="notes",
                        label="ملاحظات داخلية",
                        label_en="Internal Notes",
                        widget="textarea",
                        placeholder="ملاحظات داخلية...",
                        placeholder_en="Internal notes...",
                        rows=5,
                    ),
                ],
            ),
        ],
        chatter_enabled=True,
        chatter_title="علاقات النموذج (Odoo ORM)",
        chatter_title_en="ORM Relations",
        chatter_summary=[
            ChatterLine("Many2one", "Many2one", value_key="owner_name", fallback="غير محدد"),
            ChatterLine("Many2many", "Many2many", value_key="tags", format="join_names", fallback="—"),
            ChatterLine(
                "One2many",
                "One2many",
                value_key="activities",
                format="count",
                suffix="نشاط",
                suffix_en="activities",
            ),
        ],
        chatter_timeline_field="activities",
        chatter_timeline_label="الأنشطة والمهام (One2many)",
        chatter_timeline_label_en="Activities Timeline",
        pdf_url_template="/app/contacts/{record_id}/pdf",
        code_field="code",
    )


def build_contact_list_view() -> ListView:
    """Declarative ListView for `/app/contacts?view=list` with stage filters, Group By & Favorites."""
    return ListView(
        id=CONTACT_LIST_VIEW_ID,
        action_id="contacts_demo.contacts",
        model="contacts_demo.contact",
        record_url_template="/app/contacts/{id}",
        create_url="/app/contacts/new",
        filter_field="stage",
        filters=list(_STAGE_CHOICES),
        group_by_options=[
            ChoiceOption("stage", "المرحلة", "Stage"),
            ChoiceOption("owner_name", "المسؤول", "Owner"),
            ChoiceOption("company", "الشركة", "Company"),
        ],
        supports_favorites=True,
        columns=[
            ColumnDef("code", "الرقم", "Code", widget="badge"),
            ColumnDef("full_name", "الاسم", "Name", widget="link"),
            ColumnDef("company", "الشركة", "Company"),
            ColumnDef("owner_name", "المسؤول", "Owner"),
            ColumnDef("tags", "الوسوم", "Tags", widget="tags"),
            ColumnDef(
                "stage",
                "المرحلة",
                "Stage",
                widget="badge",
                value_map={"lead": "عميل محتمل", "qualified": "مؤهل", "customer": "عميل فعلي"},
            ),
            ColumnDef("activities", "الأنشطة", "Activities", widget="count"),
        ],
    )


def build_contact_kanban_view() -> KanbanView:
    """Declarative Drag & Drop Pipeline KanbanView for `/app/contacts?view=kanban`."""
    return KanbanView(
        id=CONTACT_KANBAN_VIEW_ID,
        action_id="contacts_demo.contacts",
        model="contacts_demo.contact",
        group_by_field="stage",
        title_field="full_name",
        subtitle_field="company",
        meta_field="email",
        owner_field="owner_name",
        tags_field="tags",
        count_field="activities",
        count_icon="ti-checklist",
        record_url_template="/app/contacts/{id}",
        create_url="/app/contacts/new",
        move_url_template="/app/contacts/{id}/move-stage",
        stages=list(_STAGE_CHOICES),
        draggable=True,
    )
