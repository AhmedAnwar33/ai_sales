from __future__ import annotations

import pytest

from framework.kernel.errors import AppError
from framework.kernel.views import (
    ColumnDef,
    Field,
    FieldGroup,
    FormView,
    enforce_form_view_rules,
    evaluate_field_condition,
    resolve_field_state,
)
from framework.web.routes_web import _compute_column_totals, _sort_dict_records


@pytest.mark.unit
def test_conditional_field_rules_and_server_side_enforcement() -> None:
    assert evaluate_field_condition({"stage": "won"}, {"stage": "won"}) is True
    assert evaluate_field_condition({"stage": ["won", "lost"]}, {"stage": "lost"}) is True
    assert evaluate_field_condition({"stage": "won"}, {"stage": "draft"}) is False

    discount_field = Field(
        name="discount_pct",
        label="الخصم",
        invisible_when={"stage": "draft"},
        readonly_when={"stage": "won"},
        required_when={"stage": "proposal"},
        permission="sales:approve_discount",
    )
    # Without permission -> invisible & readonly
    st_no_perm = resolve_field_state(discount_field, {"stage": "proposal"}, actor_permissions=frozenset({"sales:read"}))
    assert st_no_perm["invisible"] is True
    assert st_no_perm["readonly"] is True

    # With permission in proposal stage -> visible & required
    st_proposal = resolve_field_state(
        discount_field, {"stage": "proposal"}, actor_permissions=frozenset({"sales:approve_discount"})
    )
    assert st_proposal == {"invisible": False, "readonly": False, "required": True}

    view = FormView(
        id="test.deal_form",
        action_id="test.deals",
        model="test.deal",
        back_url="/app/deals",
        title_field="name",
        groups=[FieldGroup(fields=[discount_field])],
    )

    # Server rejects missing conditional required field
    with pytest.raises(AppError) as exc_req:
        enforce_form_view_rules(
            view,
            {"stage": "draft", "discount_pct": None},
            {"stage": "proposal"},
            actor_permissions=frozenset({"sales:approve_discount"}),
        )
    assert exc_req.value.code == "view.field_required"

    # Server rejects mutating conditional readonly field
    with pytest.raises(AppError) as exc_ro:
        enforce_form_view_rules(
            view,
            {"stage": "won", "discount_pct": 5},
            {"discount_pct": 25},
            actor_permissions=frozenset({"sales:approve_discount"}),
        )
    assert exc_ro.value.code == "view.field_readonly"


@pytest.mark.unit
def test_list_sorting_and_numeric_column_totals() -> None:
    rows = [
        {"company_name": "Beta", "expected_revenue": 15000},
        {"company_name": "Alpha", "expected_revenue": 25000.5},
        {"company_name": "Gamma", "expected_revenue": 10000},
    ]
    asc_rows, sf, sd = _sort_dict_records(rows, "company_name:asc")
    assert sf == "company_name" and sd == "asc"
    assert [r["company_name"] for r in asc_rows] == ["Alpha", "Beta", "Gamma"]

    desc_rows, _, sd2 = _sort_dict_records(rows, "expected_revenue:desc")
    assert sd2 == "desc"
    assert desc_rows[0]["company_name"] == "Alpha"

    cols = [
        ColumnDef("company_name", "الشركة"),
        ColumnDef("expected_revenue", "القيمة", sum_footer=True),
    ]
    totals = _compute_column_totals(rows, cols)
    assert totals == {"expected_revenue": "50,000.5"}
