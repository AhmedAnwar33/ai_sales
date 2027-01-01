from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from framework.kernel.errors import AppError


@dataclass(slots=True)
class ChoiceOption:
    """Option used by `selection`, `statusbar`, `badge`, or `one2many_table` add-row pickers."""

    value: str
    label: str
    label_en: str = ""
    icon: str = ""
    color: str = ""


@dataclass(slots=True)
class ColumnDef:
    """Column specification for `ListView` and `one2many_table` inline tables."""

    name: str
    label: str
    label_en: str = ""
    widget: str = "char"
    value_map: dict[str, str] = field(default_factory=dict)
    sortable: bool = True
    sum_footer: bool = False


def evaluate_field_condition(rule: dict[str, Any] | None, record: dict[str, Any]) -> bool:
    """Evaluate a safe JSON field condition dict (`{"stage": "done"}` or `{"stage": ["a", "b"]}`) without eval."""
    if not rule:
        return False
    for key, expected in rule.items():
        actual = record.get(key)
        if isinstance(expected, (list, tuple, set)):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


@dataclass(slots=True)
class Field:
    """Declarative Odoo-style field specification rendered via WidgetRegistry."""

    name: str
    label: str = ""
    label_en: str = ""
    widget: str = "char"
    required: bool = False
    readonly: bool = False
    placeholder: str = ""
    placeholder_en: str = ""
    autocomplete: str = ""
    # Relational & widget-specific options
    options_key: str = ""
    option_value_key: str = "id"
    option_label_key: str = "name"
    empty_option_label: str = "— غير محدد —"
    empty_option_label_en: str = "— Unassigned —"
    choices: list[ChoiceOption] = field(default_factory=list)
    # One2many inline table options
    columns: list[ColumnDef] = field(default_factory=list)
    add_action_template: str = ""
    toggle_action_template: str = ""
    delete_action_template: str = ""
    add_type_field: str = "activity_type"
    add_summary_field: str = "summary"
    add_type_choices: list[ChoiceOption] = field(default_factory=list)
    add_placeholder: str = ""
    add_placeholder_en: str = ""
    add_button_label: str = "إضافة"
    add_button_label_en: str = "Add"
    empty_create_hint: str = "احفظ السجل أولاً لإضافة العناصر المرتبطة."
    empty_create_hint_en: str = "Save the record first to add linked items."
    # Conditional rules & server-enforced field permissions (ZERO eval)
    invisible_when: dict[str, Any] = field(default_factory=dict)
    readonly_when: dict[str, Any] = field(default_factory=dict)
    required_when: dict[str, Any] = field(default_factory=dict)
    permission: str = ""
    # Monetary / Progressbar / Textarea / AI options
    currency_symbol: str = "EGP"
    max_value: int = 100
    rows: int = 5
    ai_endpoint: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def resolve_field_state(
    field_def: Field,
    record: dict[str, Any],
    *,
    actor_permissions: set[str] | frozenset[str] | None = None,
    is_superadmin: bool = False,
) -> dict[str, bool]:
    """Compute effective server + UI visibility/readonly/required flags for a Field."""
    has_perm = True
    if field_def.permission and not is_superadmin:
        perms = actor_permissions or frozenset()
        res = field_def.permission.split(":", 1)[0]
        has_perm = (
            "*:*" in perms
            or field_def.permission in perms
            or f"{res}:*" in perms
        )
    invisible = (not has_perm) or evaluate_field_condition(field_def.invisible_when, record)
    readonly = field_def.readonly or (not has_perm) or evaluate_field_condition(field_def.readonly_when, record)
    required = (not invisible) and (
        field_def.required or evaluate_field_condition(field_def.required_when, record)
    )
    return {"invisible": invisible, "readonly": readonly, "required": required}


@dataclass(slots=True)
class StatButton:
    """Odoo-style Smart Stat Button rendered in the top-end header of the Form Sheet."""

    label: str
    label_en: str = ""
    icon: str = "ti-info-circle"
    count_of: str = ""
    value_key: str = ""


@dataclass(slots=True)
class ActionButton:
    """Declarative Odoo `<header><button>` action rendered in the Form Control Bar."""

    label: str
    label_en: str = ""
    action_url_template: str = ""
    icon: str = "ti-bolt"
    style: str = "secondary"  # "primary" | "secondary" | "success" | "danger"
    confirm: str = ""
    confirm_en: str = ""
    permission: str = ""


@dataclass(slots=True)
class FieldGroup:
    """Balanced Odoo `o_group` section rendered in a 2-column responsive grid."""

    fields: list[Field] = field(default_factory=list)
    title: str = ""
    title_en: str = ""


@dataclass(slots=True)
class NotebookTab:
    """Odoo-style Notebook Tab embedded directly inside `.o-form-sheet`."""

    id: str
    label: str
    label_en: str = ""
    icon: str = ""
    badge_count_of: str = ""
    fields: list[Field] = field(default_factory=list)


@dataclass(slots=True)
class ChatterLine:
    """Metadata or relational summary item displayed in the Side Chatter Rail."""

    label: str
    label_en: str = ""
    value_key: str = ""
    format: str = "text"  # "text" | "join_names" | "count"
    fallback: str = "—"
    suffix: str = ""
    suffix_en: str = ""


@dataclass(slots=True)
class FormView:
    """
    Declarative Python replacement for Odoo XML Views + QWeb + XPath.

    Modules register a typed `FormView` into `ViewRegistry`, and other modules can
    programmatically extend it (`insert_after`, `insert_before`, `replace_field`,
    `remove_field`, `add_tab`, `add_stat_button`, `add_header_widget`) with full
    type-safety and zero fragile XPath expressions.
    """

    id: str
    action_id: str
    model: str
    back_url: str
    title_field: str
    save_label: str = "حفظ"
    save_label_en: str = "Save"
    title_placeholder: str = ""
    title_placeholder_en: str = ""
    avatar_fallback: str = "R"
    statusbar: Field | None = None
    header_widgets: list[Field] = field(default_factory=list)
    stat_buttons: list[StatButton] = field(default_factory=list)
    groups: list[FieldGroup] = field(default_factory=list)
    notebook: list[NotebookTab] = field(default_factory=list)
    chatter_enabled: bool = True
    chatter_title: str = "ملخص السجل"
    chatter_title_en: str = "Record Summary"
    chatter_summary: list[ChatterLine] = field(default_factory=list)
    chatter_timeline_field: str | None = None
    chatter_timeline_label: str = "الأنشطة"
    chatter_timeline_label_en: str = "Activities"
    pdf_url_template: str = ""
    duplicate_url_template: str = ""
    delete_url_template: str = ""
    code_field: str = ""
    action_buttons: list[ActionButton] = field(default_factory=list)

    def clone(self) -> FormView:
        return copy.deepcopy(self)

    def _find_field_location(self, target_name: str) -> tuple[list[Field], int] | None:
        for grp in self.groups:
            for idx, fld in enumerate(grp.fields):
                if fld.name == target_name:
                    return grp.fields, idx
        for tab in self.notebook:
            for idx, fld in enumerate(tab.fields):
                if fld.name == target_name:
                    return tab.fields, idx
        for idx, fld in enumerate(self.header_widgets):
            if fld.name == target_name:
                return self.header_widgets, idx
        return None

    def insert_after(self, target_field_name: str, new_field: Field) -> FormView:
        loc = self._find_field_location(target_field_name)
        if loc is None:
            raise AppError(
                "view.target_field_not_found",
                status_code=500,
                params={"view_id": self.id, "field": target_field_name},
            )
        container, idx = loc
        container.insert(idx + 1, new_field)
        return self

    def insert_before(self, target_field_name: str, new_field: Field) -> FormView:
        loc = self._find_field_location(target_field_name)
        if loc is None:
            raise AppError(
                "view.target_field_not_found",
                status_code=500,
                params={"view_id": self.id, "field": target_field_name},
            )
        container, idx = loc
        container.insert(idx, new_field)
        return self

    def replace_field(self, target_field_name: str, new_field: Field) -> FormView:
        loc = self._find_field_location(target_field_name)
        if loc is None:
            raise AppError(
                "view.target_field_not_found",
                status_code=500,
                params={"view_id": self.id, "field": target_field_name},
            )
        container, idx = loc
        container[idx] = new_field
        return self

    def remove_field(self, target_field_name: str) -> FormView:
        loc = self._find_field_location(target_field_name)
        if loc is None:
            raise AppError(
                "view.target_field_not_found",
                status_code=500,
                params={"view_id": self.id, "field": target_field_name},
            )
        container, idx = loc
        container.pop(idx)
        return self

    def add_tab(self, tab: NotebookTab, *, index: int | None = None) -> FormView:
        if index is None:
            self.notebook.append(tab)
        else:
            self.notebook.insert(index, tab)
        return self

    def add_stat_button(self, button: StatButton) -> FormView:
        self.stat_buttons.append(button)
        return self

    def add_header_widget(self, widget_field: Field) -> FormView:
        self.header_widgets.append(widget_field)
        return self


def enforce_form_view_rules(
    view: FormView,
    current_record: dict[str, Any],
    submitted: dict[str, Any],
    *,
    actor_permissions: set[str] | frozenset[str] | None = None,
    is_superadmin: bool = False,
) -> None:
    """Server-side enforcement of conditional readonly/required rules and field permissions."""
    merged = {**current_record, **submitted}
    all_fields: list[Field] = []
    for grp in view.groups:
        all_fields.extend(grp.fields)
    for tab in view.notebook:
        all_fields.extend(tab.fields)

    for fld in all_fields:
        state = resolve_field_state(
            fld, merged, actor_permissions=actor_permissions, is_superadmin=is_superadmin
        )
        if state["readonly"] and fld.name in submitted:
            if submitted[fld.name] != current_record.get(fld.name):
                raise AppError("view.field_readonly", status_code=403, params={"field": fld.name})
        if state["required"] and not state["readonly"]:
            val = merged.get(fld.name)
            if val is None or (isinstance(val, str) and not val.strip()):
                raise AppError("view.field_required", status_code=422, params={"field": fld.name})


@dataclass(slots=True)
class ListView:
    """Declarative Python List/Table View with typed columns, widgets, and quick filters."""

    id: str
    action_id: str
    model: str
    record_url_template: str
    create_url: str
    columns: list[ColumnDef] = field(default_factory=list)
    filter_field: str = ""
    filters: list[ChoiceOption] = field(default_factory=list)
    group_by_options: list[ChoiceOption] = field(default_factory=list)
    supports_favorites: bool = True
    searchable: bool = True
    bulk_export_csv: bool = True

    def clone(self) -> ListView:
        return copy.deepcopy(self)

    def add_column(self, col: ColumnDef) -> ListView:
        self.columns.append(col)
        return self

    def insert_column_after(self, target_name: str, col: ColumnDef) -> ListView:
        for idx, existing in enumerate(self.columns):
            if existing.name == target_name:
                self.columns.insert(idx + 1, col)
                return self
        raise AppError(
            "view.target_field_not_found",
            status_code=500,
            params={"view_id": self.id, "field": target_name},
        )

    def remove_column(self, target_name: str) -> ListView:
        for idx, existing in enumerate(self.columns):
            if existing.name == target_name:
                self.columns.pop(idx)
                return self
        raise AppError(
            "view.target_field_not_found",
            status_code=500,
            params={"view_id": self.id, "field": target_name},
        )


@dataclass(slots=True)
class KanbanView:
    """Declarative Pipeline Kanban View with Drag & Drop stage transitions (SortableJS + HTMX)."""

    id: str
    action_id: str
    model: str
    group_by_field: str
    title_field: str
    record_url_template: str
    create_url: str
    stages: list[ChoiceOption] = field(default_factory=list)
    subtitle_field: str = ""
    meta_field: str = ""
    owner_field: str = ""
    tags_field: str = ""
    count_field: str = ""
    count_icon: str = "ti-checklist"
    move_url_template: str = ""
    draggable: bool = True

    def clone(self) -> KanbanView:
        return copy.deepcopy(self)

    def add_stage(self, stage: ChoiceOption) -> KanbanView:
        self.stages.append(stage)
        return self


@dataclass(slots=True)
class WidgetDefinition:
    """Metadata mapping a declarative widget name to its Jinja2 partial template."""

    name: str
    template: str
    description: str = ""
    supports_form: bool = True
    supports_list: bool = True


_BUILTIN_WIDGETS: tuple[WidgetDefinition, ...] = (
    WidgetDefinition("char", "widgets/char.html", "Single-line text input"),
    WidgetDefinition("email", "widgets/email.html", "Email input with mailto hint"),
    WidgetDefinition("phone", "widgets/phone.html", "Telephone input"),
    WidgetDefinition("url", "widgets/url.html", "URL input"),
    WidgetDefinition("textarea", "widgets/textarea.html", "Multi-line notes / text area"),
    WidgetDefinition("selection", "widgets/selection.html", "Dropdown select from fixed choices"),
    WidgetDefinition("boolean_toggle", "widgets/boolean_toggle.html", "Odoo-style switch toggle"),
    WidgetDefinition("monetary", "widgets/monetary.html", "Numeric input with currency suffix"),
    WidgetDefinition("badge", "widgets/badge.html", "Read-only colored pill badge"),
    WidgetDefinition("progressbar", "widgets/progressbar.html", "Visual percentage / score bar"),
    WidgetDefinition("statusbar", "widgets/statusbar.html", "Interactive Odoo pipeline stage bar"),
    WidgetDefinition("many2one", "widgets/many2one.html", "Foreign-key selector (Many2one)"),
    WidgetDefinition("many2many_tags", "widgets/many2many_tags.html", "Interactive colored tag pills (Many2many)"),
    WidgetDefinition("one2many_table", "widgets/one2many_table.html", "Inline child records table (One2many)"),
    WidgetDefinition("ai_suggest", "widgets/ai_suggest.html", "Text field with inline AI suggest button"),
)


class WidgetRegistry:
    """Registry of reusable field widgets (extensible by themes & business modules)."""

    def __init__(self) -> None:
        self._widgets: dict[str, WidgetDefinition] = {}
        for wd in _BUILTIN_WIDGETS:
            self._widgets[wd.name] = wd

    def register(self, widget: WidgetDefinition) -> None:
        key = widget.name.strip().lower()
        if not key:
            raise AppError("widget.invalid_name", status_code=500)
        self._widgets[key] = WidgetDefinition(
            name=key,
            template=widget.template,
            description=widget.description,
            supports_form=widget.supports_form,
            supports_list=widget.supports_list,
        )

    def get(self, name: str) -> WidgetDefinition | None:
        return self._widgets.get(name.strip().lower())

    def resolve_template(self, name: str) -> str:
        wd = self.get(name)
        return wd.template if wd is not None else "widgets/char.html"

    def list_widgets(self) -> list[WidgetDefinition]:
        return list(self._widgets.values())


class ViewRegistry:
    """Central registry for declarative FormViews, ListViews, and KanbanViews with programmatic inheritance."""

    def __init__(self) -> None:
        self._views: dict[str, FormView] = {}
        self._list_views: dict[str, ListView] = {}
        self._kanban_views: dict[str, KanbanView] = {}

    def register(self, view: FormView) -> None:
        if not view.id.strip():
            raise AppError("view.invalid_id", status_code=500)
        self._views[view.id] = view.clone()

    def get(self, view_id: str) -> FormView | None:
        return self._views.get(view_id)

    def require(self, view_id: str) -> FormView:
        view = self._views.get(view_id)
        if view is None:
            raise AppError("view.not_found", status_code=404, params={"view_id": view_id})
        return view

    def extend(self, view_id: str, mutator: Callable[[FormView], None]) -> FormView:
        view = self.require(view_id)
        mutator(view)
        return view

    def list_views(self) -> list[FormView]:
        return list(self._views.values())

    # --- ListView ---
    def register_list(self, view: ListView) -> None:
        if not view.id.strip():
            raise AppError("view.invalid_id", status_code=500)
        self._list_views[view.id] = view.clone()

    def get_list(self, view_id: str) -> ListView | None:
        return self._list_views.get(view_id)

    def get_list_for_action(self, action_id: str) -> ListView | None:
        for v in self._list_views.values():
            if v.action_id == action_id:
                return v
        return None

    def extend_list(self, view_id: str, mutator: Callable[[ListView], None]) -> ListView:
        view = self._list_views.get(view_id)
        if view is None:
            raise AppError("view.not_found", status_code=404, params={"view_id": view_id})
        mutator(view)
        return view

    def list_list_views(self) -> list[ListView]:
        return list(self._list_views.values())

    # --- KanbanView ---
    def register_kanban(self, view: KanbanView) -> None:
        if not view.id.strip():
            raise AppError("view.invalid_id", status_code=500)
        self._kanban_views[view.id] = view.clone()

    def get_kanban(self, view_id: str) -> KanbanView | None:
        return self._kanban_views.get(view_id)

    def get_kanban_for_action(self, action_id: str) -> KanbanView | None:
        for v in self._kanban_views.values():
            if v.action_id == action_id:
                return v
        return None

    def extend_kanban(self, view_id: str, mutator: Callable[[KanbanView], None]) -> KanbanView:
        view = self._kanban_views.get(view_id)
        if view is None:
            raise AppError("view.not_found", status_code=404, params={"view_id": view_id})
        mutator(view)
        return view

    def list_kanban_views(self) -> list[KanbanView]:
        return list(self._kanban_views.values())
