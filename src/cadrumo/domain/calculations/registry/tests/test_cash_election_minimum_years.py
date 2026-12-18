"""The term a cobros y pagos election binds is a dated registry fact.

The expectation is RD 439/2007 art. 7.2.1.º as bundled: "deberá mantenerse durante
un plazo mínimo de tres años", in force from the first ejercicio the registry fact declares (the Real Decreto's own
entry into force) and through every supported ejercicio. The reglamento it replaced, RD 1775/2004, set the same
term in its art. 6.2.1.º: "deberá mantenerse durante un plazo mínimo de tres años".
"""

from __future__ import annotations

from datetime import date

import pytest

from ..authority import PinnedAuthorityOperation
from ..cash_election_minimum_years import cash_election_minimum_years
from ..facts.resolution import ScalarFactQuery
from ..schema_base import DateAxis
from ..schema_references import TemporalProjectionDirection
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _first_declared_ejercicio(operation: PinnedAuthorityOperation) -> int:
    return min(
        variant.valid_from.year
        for variant in operation.governed_fact("rirpf-art-7-cash-election-minimum-years").variants
        if variant.valid_from is not None
    )


@pytest.mark.parametrize("filing_year", filing_year_envelope().years)
def test_the_election_binds_for_three_years_in_every_supported_ejercicio(
    operation: PinnedAuthorityOperation, filing_year: int
) -> None:
    assert cash_election_minimum_years(filing_year=filing_year, authority=operation) == 3


def test_the_election_binds_for_three_years_from_the_first_declared_ejercicio(
    operation: PinnedAuthorityOperation,
) -> None:
    first = _first_declared_ejercicio(operation)
    assert first <= filing_year_envelope().floor, "the fact must reach every supported ejercicio"
    assert cash_election_minimum_years(filing_year=first, authority=operation) == 3


def test_the_election_binds_for_three_years_before_the_reglamento_too(operation: PinnedAuthorityOperation) -> None:
    """The earlier ejercicio reads the declared term, and the answer says it was projected back rather than authored."""
    before = _first_declared_ejercicio(operation) - 1
    assert cash_election_minimum_years(filing_year=before, authority=operation) == 3

    resolved = operation.resolve_governed_fact(
        ScalarFactQuery(
            fact_id="rirpf-art-7-cash-election-minimum-years",
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=date(before, 12, 31),
        )
    )
    assert resolved.projection_direction is TemporalProjectionDirection.BACKWARD
