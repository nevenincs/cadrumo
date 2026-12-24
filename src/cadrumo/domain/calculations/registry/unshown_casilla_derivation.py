"""What an earlier return settles about a box it does not show.

A filed return is often held with only some of its boxes: the register prints
the ones the filer filled in. The design of that edition still says how the
others follow from them, through the registry's own formulas and the sign each
box admits. This module reads those two declarations and nothing else, so a box
is settled only where the return leaves it one possible reading, and stays
unknown, never zero, everywhere else.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from ....core.casilla_id import CasillaId
from ....core.decimal.constants import ZERO
from .ids import FormulaId, LegalRefId, ParameterId, SourceRefId
from .schema_base import CasillaSignConstraint

if TYPE_CHECKING:
    from .schema import FormulaDefinition, ModeloRevision
    from .schema_formula import FormulaExpression
    from .schema_surfaces import CasillaDefinition


@dataclass(frozen=True, slots=True)
class SettledCasilla:
    """The figure a return settles for a box it does not show, and the formulas that settle it."""

    value: Decimal
    formula_ids: tuple[FormulaId, ...]
    legal_refs: tuple[LegalRefId, ...]
    source_refs: tuple[SourceRefId, ...]


@dataclass(frozen=True, slots=True)
class _Range:
    """The closed range a figure must lie in; ``None`` leaves that side open."""

    lower: Decimal | None = None
    upper: Decimal | None = None

    def within(self, other: _Range) -> _Range:
        """Narrow this range by what ``other`` admits."""
        lowers = [bound for bound in (self.lower, other.lower) if bound is not None]
        uppers = [bound for bound in (self.upper, other.upper) if bound is not None]
        return _Range(max(lowers, default=None), min(uppers, default=None))

    def negated(self) -> _Range:
        return _Range(
            None if self.upper is None else -self.upper,
            None if self.lower is None else -self.lower,
        )


_UNKNOWN: Final = _Range()


def settled_unshown_casilla(
    revision: ModeloRevision,
    shown: Mapping[CasillaId, Decimal],
    casilla_id: CasillaId,
    *,
    positive_part_only: bool,
) -> SettledCasilla | None:
    """Return the figure ``shown`` settles for the unshown ``casilla_id``, or ``None`` when it stays unknown.

    ``revision`` is the :class:`ModeloRevision`, the edition the return was filed under. The box is settled
    when its formula leaves it a single figure. Where the reader takes only
    what the box holds above zero (``positive_part_only``), a box that cannot
    be positive is settled too, at the zero that reader takes from it.
    """
    reading = _DesignReading(
        shown=shown,
        casillas={casilla.id: casilla for casilla in revision.casillas},
        formulas={formula.target_casilla_id: formula for formula in revision.formulas},
        non_negative_parameters=frozenset(
            parameter.id
            for parameter in revision.parameters
            if parameter.values and all(dated.value >= ZERO for dated in parameter.values)
        ),
    )
    found = reading.casilla(casilla_id)
    if found.lower is not None and found.lower == found.upper:
        value = found.lower
    elif positive_part_only and found.upper is not None and found.upper <= ZERO:
        value = ZERO
    else:
        return None
    if not reading.formulas_read:
        return None
    return SettledCasilla(
        value=value,
        formula_ids=tuple(formula.id for formula in reading.formulas_read),
        legal_refs=tuple(dict.fromkeys(ref for formula in reading.formulas_read for ref in formula.legal_refs)),
        source_refs=tuple(dict.fromkeys(ref for formula in reading.formulas_read for ref in formula.source_refs)),
    )


class _DesignReading:
    """One reading of an edition's formulas over the boxes a return shows."""

    def __init__(
        self,
        *,
        shown: Mapping[CasillaId, Decimal],
        casillas: Mapping[CasillaId, CasillaDefinition],
        formulas: Mapping[CasillaId, FormulaDefinition],
        non_negative_parameters: frozenset[ParameterId],
    ) -> None:
        self._shown = shown
        self._casillas = casillas
        self._formulas = formulas
        self._non_negative_parameters = non_negative_parameters
        self._open: set[CasillaId] = set()
        self.formulas_read: list[FormulaDefinition] = []

    def casilla(self, casilla_id: CasillaId) -> _Range:
        shown = self._shown.get(casilla_id)
        if shown is not None:
            return _Range(shown, shown)
        casilla = self._casillas.get(casilla_id)
        if casilla is None:
            return _UNKNOWN
        admitted = _admitted_range(casilla)
        formula = self._formulas.get(casilla_id)
        if formula is None or casilla_id in self._open:
            return admitted
        if formula not in self.formulas_read:
            self.formulas_read.append(formula)
        self._open.add(casilla_id)
        try:
            return self._expression(formula.expression).within(admitted)
        finally:
            self._open.discard(casilla_id)

    def _expression(self, expression: FormulaExpression) -> _Range:
        if expression.op is None:
            if expression.casilla_id is not None:
                return self.casilla(expression.casilla_id)
            if expression.literal is not None:
                return _Range(expression.literal, expression.literal)
            return _UNKNOWN
        if expression.op == "percent":
            return self._percent(expression.args)
        ranges = tuple(self._expression(arg) for arg in expression.args)
        match expression.op:
            case "add":
                return _total(ranges)
            case "subtract":
                return _total((ranges[0], ranges[1].negated()))
            case "negate":
                return ranges[0].negated()
            case "max":
                return _greatest(ranges)
            case "min":
                return _greatest(tuple(item.negated() for item in ranges)).negated()
            case _:
                return _UNKNOWN

    def _percent(self, args: Sequence[FormulaExpression]) -> _Range:
        """Keep only the sign of a share: its rounded amount is never restated here."""
        base, rate = args
        if rate.parameter is None or rate.parameter not in self._non_negative_parameters:
            return _UNKNOWN
        found = self._expression(base)
        return _Range(
            ZERO if found.lower is not None and found.lower >= ZERO else None,
            ZERO if found.upper is not None and found.upper <= ZERO else None,
        )


def _admitted_range(casilla: CasillaDefinition) -> _Range:
    """The range the edition admits in a box, by the sign it declares for it."""
    if casilla.constraints is not None and casilla.constraints.sign == CasillaSignConstraint.NON_NEGATIVE:
        return _Range(lower=ZERO)
    return _UNKNOWN


def _total(ranges: Sequence[_Range]) -> _Range:
    lowers = [item.lower for item in ranges if item.lower is not None]
    uppers = [item.upper for item in ranges if item.upper is not None]
    return _Range(
        sum(lowers, ZERO) if len(lowers) == len(ranges) else None,
        sum(uppers, ZERO) if len(uppers) == len(ranges) else None,
    )


def _greatest(ranges: Sequence[_Range]) -> _Range:
    lowers = [item.lower for item in ranges if item.lower is not None]
    uppers = [item.upper for item in ranges if item.upper is not None]
    return _Range(max(lowers, default=None), max(uppers) if len(uppers) == len(ranges) else None)


__all__ = ["SettledCasilla", "settled_unshown_casilla"]
