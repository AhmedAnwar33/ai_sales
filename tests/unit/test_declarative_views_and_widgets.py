from __future__ import annotations

import pytest

from framework.i18n.catalogs import I18nService
from framework.i18n.context import current_locale_var
from framework.kernel.errors import AppError
from framework.kernel.views import (
    ChoiceOption,
    ColumnDef,
    Field,
    NotebookTab,
    StatButton,
    ViewRegistry,
    WidgetDefinition,
    WidgetRegistry,
)
from framework.templates.engine import TemplateEngine
from modules.contacts_demo.views import (
    CONTACT_FORM_VIEW_ID,
    CONTACT_KANBAN_VIEW_ID,
    CONTACT_LIST_VIEW_ID,
    build_contact_form_view,
    build_contact_kanban_view,
    build_contact_list_view,
)


@pytest.mark.unit
def test_widget_registry_builtins_custom_registration_and_fallback() -> None:
    reg = WidgetRegistry()
    assert reg.resolve_template("many2one") == "widgets/many2one.html"
    assert reg.resolve_template("many2many_tags") == "widgets/many2many_tags.html"
    assert reg.resolve_template("one2many_table") == "widgets/one2many_table.html"
    assert reg.resolve_template("statusbar") == "widgets/statusbar.html"
    assert reg.resolve_template("ai_suggest") == "widgets/ai_suggest.html"
    # Unknown widgets safely fall back to char
    assert reg.resolve_template("nonexistent_widget") == "widgets/char.html"

    reg.register(WidgetDefinition("custom_rating", "widgets/custom_rating.html", "5-star rating"))
    assert reg.resolve_template("custom_rating") == "widgets/custom_rating.html"


@pytest.mark.unit
def test_declarative_form_view_programmatic_extension_replaces_xml_xpath() -> None:
    view_reg = ViewRegistry()
    base = build_contact_form_view()
    view_reg.register(base)

    # Simulate an independent business module (e.g. ai_sales) extending contacts_demo.contact_form
    def extend_for_ai_sales(view) -> None:
        view.insert_after(
            "email",
            Field("ai_score", label="تقييم الذكاء الاصطناعي", label_en="AI Score", widget="progressbar"),
        )
        view.insert_before(
            "company",
            Field(
                "deal_value",
                label="قيمة الفرصة",
                label_en="Deal Value",
                widget="monetary",
                currency_symbol="EGP",
            ),
        )
        view.add_stat_button(StatButton("AI Score", "AI Score", icon="ti-sparkles", value_key="ai_score"))
        view.add_tab(
            NotebookTab(
                id="ai_insights",
                label="رؤى الذكاء الاصطناعي",
                label_en="AI Insights",
                icon="ti-sparkles",
                fields=[
                    Field("ai_pitch", label="اقتراح الرسالة", label_en="AI Pitch", widget="ai_suggest"),
                    Field("auto_followup", label="متابعة تلقائية", label_en="Auto Follow-up", widget="boolean_toggle"),
                ],
            )
        )

    extended = view_reg.extend(CONTACT_FORM_VIEW_ID, extend_for_ai_sales)
    field_names = [f.name for f in extended.groups[0].fields]
    assert field_names == ["email", "ai_score", "owner_id", "phone", "deal_value", "company"]
    assert [t.id for t in extended.notebook] == ["activities", "notes", "ai_insights"]
    assert len(extended.stat_buttons) == 3

    # Original builder remains untouched (cloned on register)
    assert [f.name for f in base.groups[0].fields] == ["email", "owner_id", "phone", "company"]

    # Missing target field fails fast with clear AppError
    with pytest.raises(AppError) as exc:
        extended.insert_after("does_not_exist", Field("x"))
    assert exc.value.code == "view.target_field_not_found"

    # End-to-end Jinja2 rendering of generic_form.html with all widgets (Arabic RTL + English LTR)
    i18n = I18nService(default_locale="ar")
    widgets = WidgetRegistry()
    engine = TemplateEngine(i18n=i18n, widget_registry=widgets, theme_name="tabler_rtl")

    record = {
        "id": "rec-1",
        "full_name": "م. طارق منصور",
        "email": "tarek@oracon.eg",
        "phone": "+201001234567",
        "company": "أوراكون",
        "stage": "qualified",
        "owner_id": "u-1",
        "owner_name": "سارة محمود",
        "tag_ids": ["t-1"],
        "tags": [{"id": "t-1", "name": "VIP", "color": "odoo"}],
        "activities": [{"id": "a-1", "activity_type": "call", "summary": "مكالمة تعريفية", "is_done": False, "created_at": "2026-12-29T18:00"}],
        "notes": "عميل مهم",
        "ai_score": 85,
        "deal_value": 45000,
        "ai_pitch": "عرض ربط Odoo 19",
        "auto_followup": True,
    }
    options = {
        "all_tags": [{"id": "t-1", "name": "VIP", "color": "odoo"}],
        "org_users": [{"user_id": "u-1", "full_name": "سارة محمود"}],
    }

    tok = current_locale_var.set("ar")
    try:
        html_ar = engine.render_ui(
            "views/generic_form.html",
            {
                "locale": "ar",
                "view": extended,
                "record": record,
                "options": options,
                "form_mode": "detail",
                "form_action": "/app/contacts/rec-1",
            },
        )
    finally:
        current_locale_var.reset(tok)

    assert 'data-view-id="contacts_demo.contact_form"' in html_ar
    assert "o-statusbar" in html_ar
    assert "o-tag-pills" in html_ar
    assert "o-progress-bar" in html_ar
    assert "85%" in html_ar
    assert "o-switch" in html_ar
    assert "o-ai-btn" in html_ar
    assert "EGP" in html_ar
    assert "رؤى الذكاء الاصطناعي" in html_ar
    assert "مكالمة تعريفية" in html_ar

    tok_en = current_locale_var.set("en")
    try:
        html_en = engine.render_ui(
            "views/generic_form.html",
            {
                "locale": "en",
                "view": extended,
                "record": record,
                "options": options,
                "form_mode": "detail",
                "form_action": "/app/contacts/rec-1",
            },
        )
    finally:
        current_locale_var.reset(tok_en)

    assert "AI Insights" in html_en
    assert "Deal Value" in html_en
    assert "Save Contact" in html_en


@pytest.mark.unit
def test_declarative_list_and_kanban_views_registration_and_extension() -> None:
    view_reg = ViewRegistry()
    view_reg.register_list(build_contact_list_view())
    view_reg.register_kanban(build_contact_kanban_view())

    # Programmatically extend ListView (add AI score column after company)
    extended_list = view_reg.extend_list(
        CONTACT_LIST_VIEW_ID,
        lambda v: v.insert_column_after("company", ColumnDef("ai_score", "تقييم AI", "AI Score")),
    )
    assert [c.name for c in extended_list.columns][:4] == ["code", "full_name", "company", "ai_score"]

    # Programmatically extend KanbanView (add a 4th stage)
    extended_kanban = view_reg.extend_kanban(
        CONTACT_KANBAN_VIEW_ID,
        lambda v: v.add_stage(ChoiceOption("won", "صفقة ناجحة", "Won", icon="ti-trophy", color="emerald")),
    )
    assert [s.value for s in extended_kanban.stages] == ["lead", "qualified", "customer", "won"]
    assert view_reg.get_list_for_action("contacts_demo.contacts") is not None
    assert view_reg.get_kanban_for_action("contacts_demo.contacts") is not None

