"""Safe Odoo-style Domain Filter Engine (ZERO `eval`, parameterized SQLAlchemy 2.0 clauses).

Examples:
    [("stage", "=", "qualified"), ("total_score", ">=", 70)]
    ["|", ("country", "=", "EG"), ("country", "=", "SA")]
    ["!", ("stage", "in", ["disqualified", "lost"])]
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import ColumnElement, and_, inspect, not_, or_

from framework.kernel.errors import AppError

_COMPARISON_OPS = frozenset(
    {"=", "!=", ">", ">=", "<", "<=", "in", "not in", "like", "ilike", "not ilike", "=like", "=ilike"}
)
_LOGICAL_OPS = frozenset({"&", "|", "!"})


def parse_domain_json(raw: str | None) -> list[Any]:
    """Parse a JSON-encoded domain string safely without `eval()`."""
    text = (raw or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise AppError("domain.invalid_json", status_code=422, params={"detail": str(exc)}) from exc
    if not isinstance(parsed, list):
        raise AppError("domain.must_be_list", status_code=422)
    return parsed


def _normalize_domain(tokens: Sequence[Any]) -> list[Any]:
    """Insert implicit `'&'` operators between consecutive uncombined expressions (Odoo Polish notation)."""
    if not tokens:
        return []
    expected_operands = 1
    out: list[Any] = []
    for tok in tokens:
        if expected_operands == 0:
            out.insert(0, "&")
            expected_operands = 1
        out.append(tok)
        if isinstance(tok, str):
            if tok not in _LOGICAL_OPS:
                raise AppError("domain.invalid_operator", status_code=422, params={"operator": tok})
            if tok in {"&", "|"}:
                expected_operands += 1
        else:
            expected_operands -= 1
    if expected_operands != 0:
        raise AppError("domain.unbalanced_expression", status_code=422)
    return out


def _compile_leaf(
    model_cls: type[Any],
    leaf: Any,
    valid_columns: set[str],
) -> ColumnElement[bool]:
    if not isinstance(leaf, (list, tuple)) or len(leaf) != 3:
        raise AppError("domain.invalid_leaf", status_code=422, params={"leaf": str(leaf)[:120]})
    field_name, op_raw, value = leaf
    if not isinstance(field_name, str) or field_name not in valid_columns:
        raise AppError("domain.invalid_field", status_code=422, params={"field": str(field_name)})
    op = str(op_raw).strip().lower()
    if op not in _COMPARISON_OPS:
        raise AppError("domain.invalid_operator", status_code=422, params={"operator": op})

    col = getattr(model_cls, field_name)
    return _apply_operator(col, op, value)


def _apply_operator(col: Any, op: str, value: Any) -> ColumnElement[bool]:
    if op == "=":
        return col.is_(None) if value is None else (col == value)  # type: ignore[no-any-return]
    if op == "!=":
        return col.is_not(None) if value is None else (col != value)  # type: ignore[no-any-return]
    if op == ">":
        return col > value  # type: ignore[no-any-return]
    if op == ">=":
        return col >= value  # type: ignore[no-any-return]
    if op == "<":
        return col < value  # type: ignore[no-any-return]
    if op == "<=":
        return col <= value  # type: ignore[no-any-return]
    if op == "in":
        vals = list(value) if isinstance(value, (list, tuple, set)) else [value]
        return col.in_(vals)  # type: ignore[no-any-return]
    if op == "not in":
        vals = list(value) if isinstance(value, (list, tuple, set)) else [value]
        return col.not_in(vals)  # type: ignore[no-any-return]
    if op == "like":
        return col.like(f"%{value}%")  # type: ignore[no-any-return]
    if op == "ilike":
        return col.ilike(f"%{value}%")  # type: ignore[no-any-return]
    if op == "not ilike":
        return not_(col.ilike(f"%{value}%"))  # type: ignore[no-any-return]
    if op == "=like":
        return col.like(str(value))  # type: ignore[no-any-return]
    return col.ilike(str(value))  # type: ignore[no-any-return]


def compile_domain(
    model_cls: type[Any],
    domain: Sequence[Any] | None,
    *,
    allowed_fields: Iterable[str] | None = None,
) -> ColumnElement[bool] | None:
    """Compile an Odoo-style domain list into a parameterized SQLAlchemy WHERE clause."""
    if not domain:
        return None
    mapper = inspect(model_cls)
    mapped_cols = {c.key for c in mapper.column_attrs}
    valid_columns = (mapped_cols & set(allowed_fields)) if allowed_fields is not None else mapped_cols

    normalized = _normalize_domain(domain)
    stack: list[ColumnElement[bool]] = []
    for tok in reversed(normalized):
        if tok == "!":
            if not stack:
                raise AppError("domain.unbalanced_expression", status_code=422)
            stack.append(not_(stack.pop()))
        elif tok == "&":
            if len(stack) < 2:
                raise AppError("domain.unbalanced_expression", status_code=422)
            left = stack.pop()
            right = stack.pop()
            stack.append(and_(left, right))
        elif tok == "|":
            if len(stack) < 2:
                raise AppError("domain.unbalanced_expression", status_code=422)
            left = stack.pop()
            right = stack.pop()
            stack.append(or_(left, right))
        else:
            stack.append(_compile_leaf(model_cls, tok, valid_columns))

    if len(stack) != 1:
        raise AppError("domain.unbalanced_expression", status_code=422)
    return stack[0]
