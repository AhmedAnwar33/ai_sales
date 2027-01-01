"""Odoo-style declarative model logic: `computed` (`depends`/`store`/`inverse`), `related`, `onchange` & `constrains`.

Lives cleanly in `framework.runtime` (zero upward imports, zero `eval()`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from framework.kernel.errors import AppError

ComputeFn = Callable[[dict[str, Any]], Any]
InverseFn = Callable[[dict[str, Any], Any], dict[str, Any]]
OnchangeFn = Callable[[dict[str, Any], str], Any]
ConstraintFn = Callable[[dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class ComputedFieldSpec:
    """Declarative computed or related field specification (Odoo `compute`/`depends`/`store`/`inverse`/`related`)."""

    name: str
    depends: tuple[str, ...] = ()
    compute: ComputeFn | None = None
    store: bool = False
    inverse: InverseFn | None = None
    related: str | None = None
    transform: Callable[[Any], Any] | None = None

    def resolve_value(self, record_data: dict[str, Any], record_obj: Any = None) -> Any:
        """Evaluate the computed or related value against serialized data and optional ORM object."""
        if self.related:
            val = _resolve_dotted_path(record_data, record_obj, self.related)
            return self.transform(val) if self.transform is not None else val
        if self.compute is not None:
            return self.compute(record_data)
        return record_data.get(self.name)


@dataclass(frozen=True, slots=True)
class OnchangeResult:
    """Structured response from an `@onchange` handler (values delta + optional UI warning)."""

    values: dict[str, Any] = field(default_factory=dict)
    warning: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class OnchangeHandlerSpec:
    """Declarative handler invoked immediately when a watched field changes in a form draft."""

    fields: tuple[str, ...]
    handler: OnchangeFn


@dataclass(frozen=True, slots=True)
class ConstraintSpec:
    """Declarative Python constraint executed before persisting create/write changes."""

    fields: tuple[str, ...]
    validator: ConstraintFn
    name: str = ""


def _resolve_dotted_path(data: dict[str, Any], obj: Any, path: str) -> Any:
    """Resolve a dotted `related` path safely across dict keys and ORM object attributes."""
    parts = [p.strip() for p in path.split(".") if p.strip()]
    if not parts:
        return None
    # Try ORM object traversal first when available (supports Many2one relationships like `owner.full_name`)
    if obj is not None:
        cur: Any = obj
        found = True
        for part in parts:
            if isinstance(cur, dict):
                if part in cur:
                    cur = cur[part]
                else:
                    found = False
                    break
            elif hasattr(cur, part):
                cur = getattr(cur, part)
            else:
                found = False
                break
            if cur is None:
                return None
        if found:
            return cur

    # Fallback to dict traversal (supports onchange/draft payloads without an ORM instance)
    cur_d: Any = data
    for part in parts:
        if isinstance(cur_d, dict) and part in cur_d:
            cur_d = cur_d[part]
        else:
            return None
    return cur_d


def computed(
    field_name: str,
    *,
    depends: tuple[str, ...] | list[str] = (),
    store: bool = False,
    inverse: InverseFn | None = None,
) -> Callable[[ComputeFn], ComputeFn]:
    """Decorator marking a method/function as a computed field resolver on a `BaseCRUDService`."""

    def _decorator(fn: ComputeFn) -> ComputeFn:
        setattr(
            fn,
            "__aifw_computed__",
            ComputedFieldSpec(
                name=field_name,
                depends=tuple(depends),
                compute=fn,
                store=store,
                inverse=inverse,
            ),
        )
        return fn

    return _decorator


def related_field(
    field_name: str,
    path: str,
    *,
    store: bool = False,
    transform: Callable[[Any], Any] | None = None,
) -> ComputedFieldSpec:
    """Create a declarative `related` field spec pointing to a dotted field/relationship path."""
    root_dep = path.split(".", 1)[0].strip()
    return ComputedFieldSpec(
        name=field_name,
        depends=(root_dep,) if root_dep else (),
        related=path,
        store=store,
        transform=transform,
    )


def onchange(*field_names: str) -> Callable[[OnchangeFn], OnchangeFn]:
    """Decorator marking a handler as an instant `@onchange` callback for one or more fields."""

    def _decorator(fn: OnchangeFn) -> OnchangeFn:
        setattr(
            fn,
            "__aifw_onchange__",
            OnchangeHandlerSpec(fields=tuple(f.strip() for f in field_names if f.strip()), handler=fn),
        )
        return fn

    return _decorator


def constrains(*field_names: str) -> Callable[[ConstraintFn], ConstraintFn]:
    """Decorator marking a Python constraint validator executed on `create` and `write`."""

    def _decorator(fn: ConstraintFn) -> ConstraintFn:
        setattr(
            fn,
            "__aifw_constraint__",
            ConstraintSpec(
                fields=tuple(f.strip() for f in field_names if f.strip()),
                validator=fn,
                name=getattr(fn, "__name__", "constraint"),
            ),
        )
        return fn

    return _decorator


def evaluate_computed_fields(
    specs: tuple[ComputedFieldSpec, ...] | list[ComputedFieldSpec],
    record_data: dict[str, Any],
    *,
    record_obj: Any = None,
    only_stored: bool = False,
    changed_fields: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate computed/related specs in declaration order, returning `{field_name: value}`."""
    working = dict(record_data)
    computed_out: dict[str, Any] = {}
    for spec in specs:
        if only_stored and not spec.store:
            continue
        if changed_fields is not None and spec.depends:
            if not (changed_fields & set(spec.depends)):
                continue
        val = spec.resolve_value(working, record_obj=record_obj)
        working[spec.name] = val
        computed_out[spec.name] = val
    return computed_out


def apply_inverse_fields(
    specs: tuple[ComputedFieldSpec, ...] | list[ComputedFieldSpec],
    incoming_values: dict[str, Any],
    current_data: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Expand writable computed fields that define an `inverse` callback into concrete field updates.

    Returns `(remaining_values, inverse_derived_updates)`.
    """
    spec_by_name = {s.name: s for s in specs}
    remaining = dict(incoming_values)
    derived: dict[str, Any] = {}
    for fname, raw_val in list(incoming_values.items()):
        spec = spec_by_name.get(fname)
        if spec is None:
            continue
        if spec.inverse is not None:
            updates = spec.inverse(dict(current_data), raw_val)
            if isinstance(updates, dict):
                derived.update(updates)
            if not spec.store:
                remaining.pop(fname, None)
    remaining.update(derived)
    return remaining, derived


def run_constraints(
    specs: tuple[ConstraintSpec, ...] | list[ConstraintSpec],
    record_data: dict[str, Any],
    *,
    changed_fields: set[str] | None = None,
) -> None:
    """Execute matching Python `@constrains` validators, converting ValueError into 422 AppError."""
    for spec in specs:
        if changed_fields is not None and spec.fields:
            if not (changed_fields & set(spec.fields)):
                continue
        try:
            spec.validator(record_data)
        except AppError:
            raise
        except ValueError as exc:
            raise AppError(
                "validation.constraint_failed",
                status_code=422,
                params={
                    "constraint": spec.name,
                    "fields": [{"field": f, "message": str(exc)} for f in (spec.fields or ("record",))],
                },
            ) from exc


def run_onchange_handlers(
    handlers: tuple[OnchangeHandlerSpec, ...] | list[OnchangeHandlerSpec],
    computed_specs: tuple[ComputedFieldSpec, ...] | list[ComputedFieldSpec],
    *,
    changed_field: str,
    current_values: dict[str, Any],
) -> dict[str, Any]:
    """Run all matching `@onchange` handlers and cascade dependent computed fields without touching DB."""
    draft = dict(current_values)
    delta: dict[str, Any] = {}
    warning: dict[str, str] | None = None

    for spec in handlers:
        if changed_field not in spec.fields and "*" not in spec.fields:
            continue
        raw = spec.handler(dict(draft), changed_field)
        if isinstance(raw, OnchangeResult):
            if raw.values:
                draft.update(raw.values)
                delta.update(raw.values)
            if raw.warning and warning is None:
                warning = dict(raw.warning)
        elif isinstance(raw, dict):
            if "values" in raw and isinstance(raw["values"], dict):
                draft.update(raw["values"])
                delta.update(raw["values"])
                if isinstance(raw.get("warning"), dict) and warning is None:
                    warning = {str(k): str(v) for k, v in raw["warning"].items()}
            else:
                draft.update(raw)
                delta.update(raw)

    # Cascade computed fields (depends on changed_field or any onchange-updated field)
    touched = {changed_field} | set(delta.keys())
    computed_updates = evaluate_computed_fields(computed_specs, draft, changed_fields=touched)
    delta.update(computed_updates)
    return {
        "changed_field": changed_field,
        "values": delta,
        "computed": computed_updates,
        "warning": warning,
    }


__all__ = [
    "ComputedFieldSpec",
    "ConstraintSpec",
    "OnchangeHandlerSpec",
    "OnchangeResult",
    "apply_inverse_fields",
    "computed",
    "constrains",
    "evaluate_computed_fields",
    "onchange",
    "related_field",
    "run_constraints",
    "run_onchange_handlers",
]
