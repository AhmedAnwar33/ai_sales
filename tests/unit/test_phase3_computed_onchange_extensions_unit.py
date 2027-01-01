from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.extensions import (
    ExtensionFieldSpec,
    ModelExtension,
    ModelExtensionRegistry,
    split_and_validate_extension_values,
)
from framework.runtime.model_logic import (
    ComputedFieldSpec,
    ConstraintSpec,
    OnchangeHandlerSpec,
    OnchangeResult,
    apply_inverse_fields,
    evaluate_computed_fields,
    related_field,
    run_constraints,
    run_onchange_handlers,
)


@pytest.mark.unit
def test_computed_related_and_inverse_fields_evaluation() -> None:
    def _calc_total(d: dict[str, Any]) -> float:
        return round(float(d.get("qty") or 0) * float(d.get("price") or 0), 2)

    def _inv_total(cur: dict[str, Any], new_total: Any) -> dict[str, Any]:
        qty = float(cur.get("qty") or 1) or 1.0
        return {"price": round(float(new_total) / qty, 2)}

    specs = [
        ComputedFieldSpec(name="total", depends=("qty", "price"), compute=_calc_total, store=True, inverse=_inv_total),
        related_field("owner_name", "owner.full_name", transform=lambda v: str(v or "").upper()),
    ]

    orm_like = SimpleNamespace(owner=SimpleNamespace(full_name="Ahmed Ali"))
    vals = evaluate_computed_fields(specs, {"qty": 3, "price": 50.0}, record_obj=orm_like)
    assert vals["total"] == 150.0
    assert vals["owner_name"] == "AHMED ALI"

    # Stored-only filter skips non-stored related field
    stored_only = evaluate_computed_fields(specs, {"qty": 4, "price": 25.0}, only_stored=True)
    assert stored_only == {"total": 100.0}

    # Inverse expands write to `total` into underlying `price` update
    expanded, derived = apply_inverse_fields(specs, {"total": 200.0}, {"qty": 4, "price": 25.0})
    assert derived == {"price": 50.0}
    assert expanded["price"] == 50.0


@pytest.mark.unit
def test_onchange_handlers_cascade_computed_and_return_warning() -> None:
    def _on_country(data: dict[str, Any], _changed: str) -> OnchangeResult:
        if data.get("country") == "SA":
            return OnchangeResult(
                values={"currency": "SAR", "tax_rate": 15},
                warning={"title": "VAT Notice", "message": "ZATCA 15% VAT applied automatically."},
            )
        return OnchangeResult(values={"currency": "EGP", "tax_rate": 14})

    comp = [
        ComputedFieldSpec(
            name="gross_total",
            depends=("net_total", "tax_rate"),
            compute=lambda d: round(float(d.get("net_total") or 0) * (1 + float(d.get("tax_rate") or 0) / 100.0), 2),
        )
    ]
    res = run_onchange_handlers(
        [OnchangeHandlerSpec(fields=("country",), handler=_on_country)],
        comp,
        changed_field="country",
        current_values={"country": "SA", "net_total": 1000},
    )
    assert res["values"]["currency"] == "SAR"
    assert res["values"]["tax_rate"] == 15
    assert res["values"]["gross_total"] == 1150.0
    assert res["computed"] == {"gross_total": 1150.0}
    assert res["warning"] is not None and "ZATCA" in res["warning"]["message"]


@pytest.mark.unit
def test_python_constraints_raise_422_app_error() -> None:
    def _check_range(d: dict[str, Any]) -> None:
        if int(d.get("min_emp") or 0) > int(d.get("max_emp") or 0):
            raise ValueError("min_emp must be <= max_emp")

    spec = ConstraintSpec(fields=("min_emp", "max_emp"), validator=_check_range, name="check_emp_range")
    run_constraints([spec], {"min_emp": 10, "max_emp": 50})
    with pytest.raises(AppError) as exc:
        run_constraints([spec], {"min_emp": 100, "max_emp": 50})
    assert exc.value.status_code == 422
    assert exc.value.code == "validation.constraint_failed"


@pytest.mark.unit
def test_model_extension_registry_and_validation_rules() -> None:
    reg = ModelExtensionRegistry()
    reg.register(
        ModelExtension(
            target_model="contacts_demo.contact",
            module_name="loyalty_addon",
            extra_fields=(
                ExtensionFieldSpec("loyalty_tier", default="silver"),
                ExtensionFieldSpec("vip_code", required=True),
                ExtensionFieldSpec("internal_score", readonly=True),
                ExtensionFieldSpec("credit_limit", permission="finance:write"),
            ),
        )
    )
    ctx_member = OrgContext(user_id=uuid4(), org_id=uuid4(), role="member", permissions=frozenset({"contacts:write"}))

    # Missing required field -> 422
    with pytest.raises(AppError) as exc_req:
        split_and_validate_extension_values(
            ctx=ctx_member,
            model_name="contacts_demo.contact",
            values={"full_name": "Ali"},
            registry=reg,
            is_create=True,
        )
    assert exc_req.value.status_code == 422

    # Readonly field -> 403
    with pytest.raises(AppError) as exc_ro:
        split_and_validate_extension_values(
            ctx=ctx_member,
            model_name="contacts_demo.contact",
            values={"vip_code": "VIP-1", "internal_score": 99},
            registry=reg,
            is_create=True,
        )
    assert exc_ro.value.code == "crud.field_readonly"

    # Missing field permission -> 403
    with pytest.raises(AppError) as exc_perm:
        split_and_validate_extension_values(
            ctx=ctx_member,
            model_name="contacts_demo.contact",
            values={"vip_code": "VIP-1", "credit_limit": 50000},
            registry=reg,
            is_create=True,
        )
    assert exc_perm.value.code == "crud.field_forbidden"

    # Valid split populates defaults cleanly
    core, by_mod = split_and_validate_extension_values(
        ctx=ctx_member,
        model_name="contacts_demo.contact",
        values={"full_name": "Ali", "vip_code": "VIP-1"},
        registry=reg,
        is_create=True,
    )
    assert core == {"full_name": "Ali"}
    assert by_mod == {"loyalty_addon": {"vip_code": "VIP-1", "loyalty_tier": "silver"}}
    assert reg.unregister_module("loyalty_addon") == 1
    assert reg.extra_field_specs("contacts_demo.contact") == {}
