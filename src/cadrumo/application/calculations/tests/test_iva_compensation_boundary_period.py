"""Only the Modelo 303 period just before the support floor takes a stated boundary balance."""

from __future__ import annotations

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..iva_compensation_history import is_stated_boundary_period

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_QUARTERS = ("1T", "2T", "3T", "4T")
_MONTHS = tuple(f"{month:02d}" for month in range(1, 13))


def test_only_the_last_period_below_the_floor_is_the_boundary(operation: PinnedAuthorityOperation) -> None:
    envelope = filing_year_envelope()
    below = envelope.floor - 1
    boundary = {Period.from_year_and_code(below, "4T"), Period.from_year_and_code(below, "12")}
    years = (envelope.floor - 2, below, *envelope.years, envelope.horizon + 1)

    for year in years:
        for code in (*_QUARTERS, *_MONTHS, "0A"):
            period = Period.from_year_and_code(year, code)
            assert is_stated_boundary_period(period, operation=operation) is (period in boundary), period
