"""The journeys' Modelo 390 attestation instant is the owning rule's first day for the year's last period."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cadrumo.application.modelo.m303_exonerado_390_applicability_attestation import (
    modelo_390_attestation_first_day,
    modelo_390_attestation_observable_at,
)
from cadrumo.core.period import Period, PeriodKind
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ..modelo_390_attestation import year_end_attestation_observed_at, year_end_attestation_observed_at_text

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_YEARS = tuple(filing_year_envelope().years)


def _last_period(year: int, kind: PeriodKind) -> Period:
    return max((period for period in Period.calendar_periods(year) if period.kind is kind), key=lambda p: p.end_date)


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("kind", [PeriodKind.QUARTERLY, PeriodKind.MONTHLY])
def test_the_instant_falls_on_the_owning_rules_first_day_for_the_years_last_period(year: int, kind: PeriodKind) -> None:
    last = _last_period(year, kind)
    observed = year_end_attestation_observed_at(year)

    assert observed.date() == modelo_390_attestation_first_day(last)
    assert modelo_390_attestation_observable_at(observed_at=observed, captured_at=observed, period=last)
    day_before = observed - timedelta(days=1)
    assert not modelo_390_attestation_observable_at(observed_at=day_before, captured_at=observed, period=last)


@pytest.mark.parametrize("year", _YEARS)
def test_the_instant_is_the_one_the_journeys_wrote_before(year: int) -> None:
    # The instant each journey stated before sharing the helper: noon UTC on the next 1 January.
    stated = datetime(year + 1, 1, 1, 12, tzinfo=UTC)

    assert year_end_attestation_observed_at(year) == stated
    assert year_end_attestation_observed_at_text(year) == stated.isoformat()
