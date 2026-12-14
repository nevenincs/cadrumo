"""A ``min`` or ``max`` settles only when its unresolved operands provably cannot win.

The Modelo 130 box 15 shape, ``min(carry, max(0, box 14))``, is the motivating
case: with no earlier quarter the carry is zero, and a box 14 that cannot be
worked out is still at least zero, so the minimum is zero whatever it holds. Any
other unresolved operand keeps the result unresolved rather than read as zero.
"""

from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.casilla_id import validated_casilla_id
from ..formula_expression import evaluate_expression
from ..formula_runtime_ops import UnresolvedFormulaDependencyError
from ..schema_formula import FormulaExpression

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_UNRESOLVED_BOX = validated_casilla_id("14")


def _box() -> FormulaExpression:
    return FormulaExpression(casilla_id=_UNRESOLVED_BOX)


def _literal(value: str) -> FormulaExpression:
    return FormulaExpression(literal=Decimal(value))


def _floored(floor: str) -> FormulaExpression:
    return FormulaExpression(op="max", args=(_literal(floor), _box()))


def _capped(cap: str) -> FormulaExpression:
    return FormulaExpression(op="min", args=(_literal(cap), _box()))


def _evaluate(expression: FormulaExpression, *, carry: str) -> Decimal:
    return evaluate_expression(
        expression,
        operation=pinned_operation_for_tests(),
        values={},
        binding_values={"carry": Decimal(carry)},
        parameters={},
        date_context={},
        relation_values={},
        unresolved_relation_ids=frozenset(),
        unresolved_casilla_ids={_UNRESOLVED_BOX},
        operand_refs=[],
        operand_casilla_refs=[],
        operand_values=[],
    )


def _min_of_carry_and(other: FormulaExpression) -> FormulaExpression:
    return FormulaExpression(op="min", args=(FormulaExpression(binding="carry"), other))


def test_a_zero_carry_caps_a_floored_unknown_at_zero() -> None:
    assert _evaluate(_min_of_carry_and(_floored("0")), carry="0") == Decimal("0")


def test_a_carry_below_the_floor_is_the_minimum() -> None:
    assert _evaluate(_min_of_carry_and(_floored("0")), carry="-3.50") == Decimal("-3.50")


@pytest.mark.parametrize("carry", ["0.01", "250.00"])
def test_a_carry_above_the_floor_leaves_the_minimum_unresolved(carry: str) -> None:
    with pytest.raises(UnresolvedFormulaDependencyError) as raised:
        _evaluate(_min_of_carry_and(_floored("0")), carry=carry)
    assert raised.value.dependency_ids == (_UNRESOLVED_BOX,)


def test_an_unbounded_unknown_leaves_the_minimum_unresolved() -> None:
    with pytest.raises(UnresolvedFormulaDependencyError):
        _evaluate(_min_of_carry_and(_box()), carry="0")


def test_a_capped_unknown_cannot_lift_a_maximum_above_the_cap() -> None:
    maximum = FormulaExpression(op="max", args=(FormulaExpression(binding="carry"), _capped("10")))
    assert _evaluate(maximum, carry="10") == Decimal("10")
    with pytest.raises(UnresolvedFormulaDependencyError):
        _evaluate(maximum, carry="9.99")


def test_a_minimum_of_only_unknowns_stays_unresolved() -> None:
    with pytest.raises(UnresolvedFormulaDependencyError):
        _evaluate(FormulaExpression(op="min", args=(_floored("0"), _floored("5"))), carry="0")
