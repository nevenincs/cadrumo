"""The Declarations calendar keeps a period in progress whose filing window opens after its range."""

from __future__ import annotations

from datetime import date

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource
from ...workbench_generation_calendar import calendar_query_range
from ..calendar import build_overview_calendar
from ..calendar_models import OverviewCalendar
from .calendar_test_support import profile as calendar_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SUPPORT = PublishedGovernedFactSource().supported_filing_years()


def _calendar(operation: PinnedAuthorityOperation, as_of: date, *, include_started_periods: bool) -> OverviewCalendar:
    return build_overview_calendar(
        calendar_profile(),
        calendar_query_range(as_of),
        operation=operation,
        today=as_of,
        include_started_periods=include_started_periods,
    )


def _addresses(calendar: OverviewCalendar) -> set[tuple[str, int, str]]:
    return {(entry.modelo, entry.period.filing_year, entry.period.registry_token) for entry in calendar.entries}


@pytest.mark.parametrize("filing_year", _SUPPORT.years)
def test_the_last_quarter_in_progress_is_listed_with_its_deadline(
    authority_operation: PinnedAuthorityOperation, filing_year: int
) -> None:
    """The fourth quarter has begun, so its returns are listed though their windows open next year."""
    as_of = date(filing_year, 11, 30)
    query_range = calendar_query_range(as_of)

    window_only = _addresses(_calendar(authority_operation, as_of, include_started_periods=False))
    calendar = _calendar(authority_operation, as_of, include_started_periods=True)

    for modelo in ("303", "130"):
        assert (modelo, filing_year, "4T") not in window_only, "the range alone already reaches this window"
        entry = next(
            item
            for item in calendar.entries
            if (item.modelo, item.period.filing_year, item.period.registry_token) == (modelo, filing_year, "4T")
        )
        assert entry.opens_on > query_range.to_date
        assert entry.adjusted_closes_on >= entry.opens_on
    # Keeping started periods adds rows; it never drops one the windows placed.
    assert window_only <= _addresses(calendar)


@pytest.mark.parametrize("filing_year", _SUPPORT.years)
def test_a_period_not_yet_begun_waits_for_its_window(
    authority_operation: PinnedAuthorityOperation, filing_year: int
) -> None:
    """Before the fourth quarter starts, its returns are not listed ahead of their window."""
    as_of = date(filing_year, 9, 30)

    calendar = _calendar(authority_operation, as_of, include_started_periods=True)

    assert ("303", filing_year, "4T") not in _addresses(calendar)
    assert ("303", filing_year, "3T") in _addresses(calendar)
