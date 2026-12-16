"""The Art. 81.2 increment reaches the calculate path as a resolved fact.

The domain aggregate is proven against the manual's oracles in its own module.
What this covers is the WIRING: that the injector is reached with a real
registry snapshot, resolves its cap from the registry rather than a literal, and
lands the value at the key the binding declares.

Nothing here asserts a casilla value, because the 0613 formula still consumes
its old terms. That is the point of landing the injector separately — the fact
is produced and available, and no computed figure moves until the formula is
rewritten to read it.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.authored_editions import authored_revisions_where
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.contribuyente.descendant import DescendantInfo
from ....domain.contribuyente.descendant_facts import descendant_facts_from_list
from ....domain.contribuyente.guarderia_mensual import parse_guarderia_mensual
from ..profile_derived_facts import (
    declared_profile_selectors,
    guarderia_cap_anual,
    inject_derived_incremento_guarderia_facts,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_KEY = "renta_family.incremento_guarderia"


def _declaring_edition() -> int:
    """The newest authored Modelo 100 edition whose bindings declare the increment selector."""
    declaring = authored_revisions_where(
        "100",
        lambda revision: _KEY in declared_profile_selectors(revision),
    )
    return declaring[-1].valid_from.year


_YEAR = _declaring_edition()


def _snapshot(year: int = _YEAR) -> RegistrySnapshot:
    return published_snapshot("100", filing_year=year, period="0A")


def _facts(child: DescendantInfo, *, authority: GovernedFactSource) -> dict[str, Any]:
    return dict(descendant_facts_from_list((child,), authority=authority))


def _manual_worked_child() -> DescendantInfo:
    """The manual's hijo mayor, on its REAL facts.

    Born 2 September three years before the exercise and turning three within the period; the mother is
    entitled May to August; the nursery's complete months are January to June.
    The two month sets share May and June, so the basis is two months.

    The birth date and both month sets are the point. An earlier version used a
    child who was two all year with the nursery moved to May and June, which
    reached the same figure without ever intersecting anything.
    """
    return DescendantInfo(
        birth_date=date(_YEAR - 3, 9, 2),
        meses_madre_trabajo=(5, 6, 7, 8),
        gastos_guarderia_mensuales=parse_guarderia_mensual("1-6:1145", field="test"),
        # The manual's own child turns three in September, and states that month as
        # the second-cycle ceiling: "hasta el mes previo al inicio del segundo ciclo
        # de educación infantil (septiembre)". Declared rather than defaulted, because
        # the application never infers it -- see DescendantInfo._segundo_ciclo_window.
        segundo_ciclo_infantil_inicio_mes=9,
    )


def test_the_binding_declares_the_selector_the_injector_writes() -> None:
    """Without this the injector is inert and every other assertion is vacuous.

    The derived path is gated on a declared consuming selector, so a binding
    that named a different key would leave the fact unwritten and the casilla
    silently unresolved — with no failure anywhere to say so.
    """
    assert _KEY in declared_profile_selectors(_snapshot().revision)


def test_the_cap_resolves_from_the_registry_parameter() -> None:
    """The 1.000 figure comes from the parameter, not from a literal in code.

    It previously existed only inside the formula expression, which the
    application layer cannot read.
    """
    assert guarderia_cap_anual(_snapshot()) == Decimal("1000")


def test_the_injector_lands_the_manual_worked_figure() -> None:
    """End of the wiring: a real snapshot in, the manual's 166,67 out."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        index = _facts(_manual_worked_child(), authority=_authority_operation_for_test)

        inject_derived_incremento_guarderia_facts(
            index,
            _snapshot(),
            declared_profile_selectors(_snapshot().revision),
            operation=_authority_operation_for_test,
        )

        assert index[_KEY] == Decimal("166.67")


def test_the_injector_is_inert_where_no_consumer_is_declared() -> None:
    """The gate must gate. A revision declaring no binding gets no fact.

    Positive control for the assertion above: without it, an injector that
    ignored the gate entirely would pass every other test here.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        index = _facts(_manual_worked_child(), authority=_authority_operation_for_test)

        inject_derived_incremento_guarderia_facts(
            index, _snapshot(), frozenset(), operation=_authority_operation_for_test
        )

        assert _KEY not in index


def test_a_stored_value_at_the_derived_key_is_overwritten() -> None:
    """The path is derived, so a stored fact there can only be stale or planted.

    Deferring to it would substitute an operator's number for the law's — the
    same defect the sibling guardería injector documents.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        index = _facts(_manual_worked_child(), authority=_authority_operation_for_test)
        index[_KEY] = Decimal("999999")

        inject_derived_incremento_guarderia_facts(
            index,
            _snapshot(),
            declared_profile_selectors(_snapshot().revision),
            operation=_authority_operation_for_test,
        )

        assert index[_KEY] == Decimal("166.67")


def test_a_childless_profile_resolves_to_zero_rather_than_absent() -> None:
    """Zero is the computed answer for a filer with no descendants.

    Distinct from the unresolvable cases, which leave the fact ABSENT so the
    casilla stays visibly unresolved instead of reading as a computed nil.
    """
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        index: dict[str, Any] = {}

        inject_derived_incremento_guarderia_facts(
            index,
            _snapshot(),
            declared_profile_selectors(_snapshot().revision),
            operation=_authority_operation_for_test,
        )

        assert index[_KEY] == Decimal("0")
