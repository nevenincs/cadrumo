"""A casilla a redirected binding writes has no value while that binding is unresolved.

No casilla of Modelo 130 binds the binding that sums the year's retenciones: a
governed routing fact writes its value to casilla 06. When the resolver cannot
settle that binding, casilla 06 must stay absent like any bound casilla whose
binding is unresolved, never read as an unsupplied zero, so the payment it
lowers is not worked out from a figure nobody knows. A figure typed in the box
still wins, and a binding nobody reported unresolved keeps the ordinary reading.

Each case reads the published Modelo 130 revision and its redirects in force
through the pinned authority, for every supported year of the registry envelope.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from .....core.casilla_id import CasillaId, validated_casilla_id
from ..authority import PinnedAuthorityOperation
from ..binding_grade_cap_reach import binding_output_redirects, snapshot_reach_date
from ..formula_initial_values import InitialCasillaValues, initial_values
from ..ids import BindingId
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _seed(
    operation: PinnedAuthorityOperation,
    year: int,
    *,
    unresolved: bool,
    inputs: dict[CasillaId, Decimal] | None = None,
) -> tuple[InitialCasillaValues, BindingId, CasillaId]:
    """Seed the third quarter with every binding at zero but the redirected one, unresolved when asked."""
    snapshot = operation.snapshot("130", filing_year=year, period="3T")
    redirects = binding_output_redirects(
        snapshot.revision, authority=operation, effective_date=snapshot_reach_date(snapshot)
    )
    ((binding_id, (casilla_id,)),) = redirects.items()
    seeded = initial_values(
        snapshot.revision,
        inputs or {},
        binding_values={binding.id: Decimal(0) for binding in snapshot.revision.bindings if binding.id != binding_id},
        target_period=snapshot.period,
        unresolved_binding_ids=frozenset({binding_id}) if unresolved else frozenset(),
        redirected_binding_casillas=redirects,
    )
    return seeded, binding_id, casilla_id


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_an_unresolved_redirected_binding_leaves_its_box_without_a_value(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    seeded, _binding_id, casilla_id = _seed(operation, year, unresolved=True)

    assert casilla_id == "06"
    assert casilla_id in seeded.unresolved_casilla_ids
    assert casilla_id not in seeded.values


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_typed_figure_wins_over_an_unresolved_redirected_binding(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    typed = Decimal("45.60")
    seeded, _binding_id, casilla_id = _seed(
        operation, year, unresolved=True, inputs={validated_casilla_id("06"): typed}
    )

    assert casilla_id not in seeded.unresolved_casilla_ids
    assert seeded.values[casilla_id] == typed


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_redirected_binding_nobody_reported_unresolved_keeps_the_unsupplied_input_reading(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    seeded, _binding_id, casilla_id = _seed(operation, year, unresolved=False)

    assert casilla_id not in seeded.unresolved_casilla_ids
    assert seeded.values[casilla_id] == Decimal(0)
