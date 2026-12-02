"""The profile facts a declaration's calculation reads every time it runs, and those the profile leaves unstated.

A binding the registry sources from one profile fact has no value the filer
states on the declaration: the calculation reads the fact from the profile and
refuses while the profile does not state it. The facts a formula reads outside
any branch are read by every calculation of the :class:`ModeloRevision` held in
a :class:`RegistrySnapshot`, so they are owed
before the first one runs. The workbench names them up front from here, and a
refused calculation names them beside the facts its evaluation found missing,
so the filer answers them in one go rather than one refusal at a time.
"""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING

from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.profile_bindings import ProfileProvider
from ...domain.calculations.registry.schema import ModeloRevision, RegistrySnapshot
from ...domain.calculations.registry.schema_formula import FormulaExpression
from ...domain.user_profile.registry_contract import profile_binding_selectors
from ...domain.user_profile.schema import ProfileSchemaDefinition
from ..operations.next_step import is_profile_field_path
from .work_missing_input import override_admitted

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..aggregation.source_mesh import CalculationSourceResolution

#: The operators that read only the operand their first argument selects; the others read every argument.
_BRANCHING_OPERATORS = frozenset({"if_then_else", "require_condition"})


def profile_fact_path(revision: ModeloRevision, binding_id: BindingId, schema: ProfileSchemaDefinition) -> str | None:
    """The one profile field ``binding_id`` reads, or ``None`` when it reads no single scalar fact.

    ``revision`` is the :class:`ModeloRevision` that declares the binding.
    """
    binding = next((item for item in revision.bindings if item.id == binding_id), None)
    if binding is None:
        return None
    provider = binding.provider
    if not isinstance(provider, ProfileProvider) or provider.repeating or provider.collection is not None:
        return None
    selectors = profile_binding_selectors(provider)
    if len(selectors) != 1:
        return None
    (selector,) = selectors
    path = selector if selector in schema.field_paths else schema.path_for_model_selector(selector)
    return path if path is not None and is_profile_field_path(path) else None


def _always_read(expression: FormulaExpression) -> Iterator[BindingId]:
    """The bindings ``expression`` reads whatever its branches select: a branch's condition, never its operands."""
    if expression.binding is not None:
        yield expression.binding
    if expression.date_binding is not None:
        yield expression.date_binding
    operands = expression.args[:1] if expression.op in _BRANCHING_OPERATORS else expression.args
    for operand in operands:
        yield from _always_read(operand)


def always_read_binding_ids(revision: ModeloRevision) -> tuple[BindingId, ...]:
    """The bindings some formula of ``revision`` reads on every evaluation, in formula order, each once.

    ``revision`` is the :class:`ModeloRevision` whose formulas are walked.
    """
    return tuple(
        dict.fromkeys(binding for formula in revision.formulas for binding in _always_read(formula.expression))
    )


def resolved_binding_ids(resolution: CalculationSourceResolution) -> frozenset[BindingId]:
    """The bindings ``resolution`` gave a scalar value on any channel."""
    return frozenset(
        (
            *resolution.binding_values,
            *resolution.enum_binding_values,
            *resolution.date_binding_values,
            *resolution.boolean_binding_values,
        )
    )


def unstated_profile_fact_paths(
    snapshot: RegistrySnapshot,
    resolved: AbstractSet[BindingId],
    *,
    period: str,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """The profile fields every calculation of ``snapshot`` reads whose bindings have no value in ``resolved``.

    ``snapshot`` is the :class:`RegistrySnapshot` of the revision calculated.

    A binding the filer may state on the declaration for ``period`` is not
    owed by the profile and is left out.
    """
    schema = operation.profile_schema()
    layout = operation.form_layout(snapshot.modelo.id, snapshot.revision.id)
    paths: list[str] = []
    for binding_id in always_read_binding_ids(snapshot.revision):
        if binding_id in resolved:
            continue
        path = profile_fact_path(snapshot.revision, binding_id, schema)
        if path is None or path in paths or override_admitted(snapshot, binding_id, period=period, layout=layout):
            continue
        paths.append(path)
    return tuple(paths)


__all__ = ["always_read_binding_ids", "profile_fact_path", "resolved_binding_ids", "unstated_profile_fact_paths"]
