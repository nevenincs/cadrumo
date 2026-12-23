"""Say that a calculation gives no result yet, and which inputs its result still waits on.

A calculation keeps what it could work out as a draft and leaves a box empty
where a source gave nothing. When the empty box is the one that holds the
declaration's result, the draft is not ready, whatever else it holds; this
names that box and, among everything the run left without a value, only the
inputs the result reads. A result of zero is a value, so a nil return is ready.
"""

from __future__ import annotations

from collections.abc import Iterable

from ...core.casilla_id import CasillaId
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.runtime_graph import expression_binding_refs, expression_casilla_refs
from ...domain.calculations.registry.schema import ModeloRevision
from .projection_unresolved import ModeloProjectionUnresolvedBinding, ModeloProjectionUnresolvedCasilla
from .settlement_casilla import declaration_result_casillas
from .work_calculation_contracts import ModeloWorkCalculateMissingResult


def calculation_missing_result(
    modelo: str,
    revision: ModeloRevision,
    *,
    unresolved_bindings: tuple[ModeloProjectionUnresolvedBinding, ...],
    unresolved_casillas: tuple[ModeloProjectionUnresolvedCasilla, ...],
    language: OutputLanguage,
    operation: PinnedAuthorityOperation,
) -> ModeloWorkCalculateMissingResult | None:
    """The result boxes the run left without a value and the inputs they wait on, or ``None`` when it gives a result.

    ``None`` too for a modelo that names no result box, such as an informative return.

    ``revision`` is the :class:`ModeloRevision`, the registry revision the modelo was calculated against.
    """
    result = declaration_result_casillas(modelo, revision, authority=operation)
    if result is None:
        return None
    printed = {
        row.casilla_id: row.box for row in (*unresolved_casillas, *unresolved_bindings) if row.casilla_id is not None
    }
    missing = tuple(casilla_id for casilla_id in result.casilla_ids if casilla_id in printed)
    if not missing:
        return None
    awaited = _awaited_bindings(revision, missing, unresolved_bindings, frozenset(printed))
    boxes = _box_list(printed[casilla_id] or casilla_id for casilla_id in missing)
    awaited_boxes = _box_list(row.box for row in awaited if row.box is not None)
    words = (
        tr(
            "application.modelo.calculate_missing_result.awaiting",
            locale=language.value,
            boxes=boxes,
            awaited=awaited_boxes,
        )
        if awaited_boxes
        else tr("application.modelo.calculate_missing_result.unexplained", locale=language.value, boxes=boxes)
    )
    return ModeloWorkCalculateMissingResult(
        casilla_ids=missing, awaited_binding_ids=tuple(row.binding_id for row in awaited), words=words
    )


def _box_list(numbers: Iterable[str]) -> str:
    return ", ".join(sorted(set(numbers), key=lambda number: (len(number), number)))


def _awaited_bindings(
    revision: ModeloRevision,
    missing: tuple[CasillaId, ...],
    unresolved_bindings: tuple[ModeloProjectionUnresolvedBinding, ...],
    empty: frozenset[CasillaId],
) -> tuple[ModeloProjectionUnresolvedBinding, ...]:
    """The unresolved bindings ``missing`` reads, directly or through other empty boxes, in the order reported."""
    formulas = {formula.target_casilla_id: formula.expression for formula in revision.formulas}
    seen: set[CasillaId] = set()
    read: set[BindingId] = set()
    frontier = list(missing)
    while frontier:
        casilla_id = frontier.pop()
        if casilla_id in seen:
            continue
        seen.add(casilla_id)
        expression = formulas.get(casilla_id)
        if expression is None:
            continue
        read.update(expression_binding_refs(expression))
        frontier.extend(operand for operand in expression_casilla_refs(expression) if operand in empty)
    return tuple(row for row in unresolved_bindings if row.binding_id in read or row.casilla_id in seen)


__all__ = ["calculation_missing_result"]
