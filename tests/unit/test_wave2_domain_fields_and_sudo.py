from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime import fields
from framework.runtime.domain import compile_domain, parse_domain_json
from modules.contacts_demo.models import Contact


@pytest.mark.unit
def test_domain_compiler_supports_polish_boolean_ops_and_blocks_invalid_fields() -> None:
    clause = compile_domain(
        Contact,
        [
            "|",
            ("stage", "=", "qualified"),
            ("stage", "=", "customer"),
            ("company", "ilike", "رواد"),
            "!",
            ("email", "in", ["spam@bad.com"]),
        ],
    )
    assert clause is not None
    sql_str = str(select(Contact).where(clause))
    assert "OR" in sql_str and "AND" in sql_str and "NOT" in sql_str

    parsed = parse_domain_json('[["stage", "=", "lead"]]')
    assert parsed == [["stage", "=", "lead"]]

    with pytest.raises(AppError) as exc_field:
        compile_domain(Contact, [("__class__", "=", "hack")])
    assert exc_field.value.code == "domain.invalid_field"

    with pytest.raises(AppError) as exc_op:
        compile_domain(Contact, [("stage", "eval", "1=1")])
    assert exc_op.value.code == "domain.invalid_operator"

    with pytest.raises(AppError) as exc_json:
        parse_domain_json("{not_a_list: true}")
    assert exc_json.value.status_code == 422


@pytest.mark.unit
def test_org_context_permissions_and_explicit_audited_sudo() -> None:
    ctx = OrgContext(
        user_id=uuid4(),
        org_id=uuid4(),
        role="member",
        permissions=frozenset({"contacts:read", "ai_sales:read"}),
    )
    assert ctx.has_permission("contacts", "read") is True
    assert ctx.has_permission("contacts", "write") is False

    with pytest.raises(ValueError, match="explicit audit reason"):
        ctx.sudo("   ")

    elevated = ctx.sudo("Backfill migration sync")
    assert elevated.is_sudo is True
    assert elevated.sudo_reason == "Backfill migration sync"
    assert elevated.user_id == ctx.user_id
    assert elevated.org_id == ctx.org_id
    assert elevated.has_permission("contacts", "write") is True


@pytest.mark.unit
def test_fields_p1_additions_and_html_sanitizer() -> None:
    assert hasattr(fields, "Date")
    assert hasattr(fields, "Binary")
    assert hasattr(fields, "Image")
    assert hasattr(fields, "Html")
    assert hasattr(fields, "ActiveMixin")

    dirty = '<p onclick="alert(1)">مرحباً</p><script>steal()</script><a href="javascript:evil()">link</a>'
    clean = fields.sanitize_html_fragment(dirty)
    assert "<script" not in clean.lower()
    assert "onclick" not in clean.lower()
    assert "javascript:" not in clean.lower()
    assert "مرحباً" in clean
