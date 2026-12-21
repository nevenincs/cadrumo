"""Tests for filing-period construction and boundary helpers."""

from __future__ import annotations

from datetime import date

import pytest

from ...core.period import Period, PeriodError
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..calculations.registry.authority import PinnedAuthorityOperation
from ..period import (
    PeriodValidationError,
    RegistryPeriodError,
    calculation_filing_date,
    period_end_date,
    period_start_date,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_CONTIGUOUS_REGISTRY_PERIODS = (
    "1T",
    "2T",
    "3T",
    "4T",
    "0A",
    *(f"{month:02d}" for month in range(1, 13)),
)


def test_bare_tokens_resolve_with_explicit_year() -> None:
    for filing_year, code in (
        (_HORIZON, "1T"),
        (_HORIZON, "4T"),
        (_HORIZON, "03"),
        (_HORIZON, "12"),
        (_HORIZON, "0A"),
        (_HORIZON, "1P"),
        (_HORIZON, "2P"),
        (_HORIZON, "3P"),
    ):
        period = Period.from_year_and_code(filing_year, code)
        assert period.filing_year == filing_year, code
        assert period.registry_token == code, code


def test_period_refusals_stay_at_their_boundaries(operation: PinnedAuthorityOperation) -> None:
    for combined in (f"{_HORIZON}Q1", f"{_HORIZON}-1T", f"{_HORIZON}-03", "2026A", str(_HORIZON), "2026P1"):
        with pytest.raises(PeriodError, match=r"invalid period code"):
            Period.from_year_and_code(_HORIZON, combined)

    with pytest.raises(RegistryPeriodError, match=r"invalid registry period") as start_info:
        period_start_date(_HORIZON, "ZZ", authority=operation)
    assert type(start_info.value) is PeriodValidationError
    with pytest.raises(RegistryPeriodError, match=r"invalid registry period") as end_info:
        period_end_date(_HORIZON, "ZZ", authority=operation)
    assert type(end_info.value) is PeriodValidationError


def test_registry_period_boundaries(operation: PinnedAuthorityOperation) -> None:
    """Boundary helpers return literal AEAT calendar windows.

    The Modelo 202 IS pago-fraccionado instalment claves map to their
    AEAT instruction payment months, not to derived quarter ranges.
    """

    for registry_period, start, end in (
        ("1T", date(_HORIZON, 1, 1), date(_HORIZON, 3, 31)),
        ("2T", date(_HORIZON, 4, 1), date(_HORIZON, 6, 30)),
        ("3T", date(_HORIZON, 7, 1), date(_HORIZON, 9, 30)),
        ("4T", date(_HORIZON, 10, 1), date(_HORIZON, 12, 31)),
        ("0A", date(_HORIZON, 1, 1), date(_HORIZON, 12, 31)),
        ("1P", date(_HORIZON, 4, 1), date(_HORIZON, 4, 30)),
        ("2P", date(_HORIZON, 10, 1), date(_HORIZON, 10, 31)),
        ("3P", date(_HORIZON, 12, 1), date(_HORIZON, 12, 31)),
    ):
        assert period_start_date(_HORIZON, registry_period, authority=operation) == start, registry_period
        assert period_end_date(_HORIZON, registry_period, authority=operation) == end, registry_period


@pytest.mark.parametrize("registry_period", _CONTIGUOUS_REGISTRY_PERIODS)
def test_contiguous_helper_boundaries_match_canonical_period(
    registry_period: str, operation: PinnedAuthorityOperation
) -> None:
    """All contiguous calculation-date paths must end on the typed period end."""
    period = Period.from_year_and_code(_HORIZON, registry_period)

    assert period_start_date(_HORIZON, registry_period, authority=operation) == period.start_date
    assert period_end_date(_HORIZON, registry_period, authority=operation) == period.end_date
    assert calculation_filing_date(period, authority=operation) == period.end_date


@pytest.mark.parametrize(
    ("registry_period", "expected"),
    (
        ("4P", date(_HORIZON, 12, 31)),
        ("EVENT-1", date(_HORIZON, 12, 31)),
        ("EVENT-42", date(_HORIZON, 12, 31)),
    ),
)
def test_calculation_filing_date_keeps_explicit_non_span_fallback_and_strict_refusal(
    registry_period: str,
    expected: date,
    operation: PinnedAuthorityOperation,
) -> None:
    """Calculation-only periods use the declared fallback without gaining a range."""
    period = Period.from_year_and_code(_HORIZON, registry_period)

    assert calculation_filing_date(period, authority=operation) == expected
    with pytest.raises(PeriodValidationError, match=r"invalid registry period"):
        period_start_date(_HORIZON, registry_period, authority=operation)
    with pytest.raises(PeriodValidationError, match=r"invalid registry period"):
        period_end_date(_HORIZON, registry_period, authority=operation)
