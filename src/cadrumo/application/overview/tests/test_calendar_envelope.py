"""A calendar range reaching outside the filing-year envelope reads as projected, with its registry deadlines."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_references import TemporalSupportEnvelope
from ..calendar import build_overview_calendar
from ..calendar_envelope import OverviewCalendarSupportState, calendar_support_state
from ..calendar_models import OverviewCalendarEntrySource, OverviewCalendarRange
from ..read_calendar_projection import OverviewCalendarSnapshot
from .calendar_test_support import profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _year(year: int) -> OverviewCalendarRange:
    return OverviewCalendarRange(from_date=date(year, 1, 1), to_date=date(year, 12, 31))


def _snapshot(operation: PinnedAuthorityOperation, year: int) -> OverviewCalendarSnapshot:
    envelope = operation.supported_filing_years()
    calendar = build_overview_calendar(
        profile(), _year(year), operation=operation, today=date(envelope.horizon, 6, 1), raw_values={}
    )
    snapshot = OverviewCalendarSnapshot.from_calendar(calendar, envelope=envelope)
    assert snapshot.to_calendar() == calendar
    return snapshot


def _registry_rows(snapshot: OverviewCalendarSnapshot) -> int:
    return sum(row.source is OverviewCalendarEntrySource.REGISTRY_DEADLINE for row in snapshot.entries)


def test_the_served_envelope_is_the_pinned_catalogue(authority_operation: PinnedAuthorityOperation) -> None:
    envelope = authority_operation.supported_filing_years()
    support = _snapshot(authority_operation, envelope.horizon).support

    assert (support.floor, support.horizon, support.hard_ceiling) == (
        envelope.floor,
        envelope.horizon,
        envelope.hard_ceiling,
    )


def test_the_horizon_is_supported_and_the_floor_reads_the_year_before_it_as_projected(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    envelope = authority_operation.supported_filing_years()
    horizon = _snapshot(authority_operation, envelope.horizon)
    floor = _snapshot(authority_operation, envelope.floor)

    assert horizon.support.state is OverviewCalendarSupportState.SUPPORTED
    assert _registry_rows(horizon)
    # A calendar year covers the filing year before it, which for the floor lies below the span.
    assert floor.support.state is OverviewCalendarSupportState.PROJECTED
    assert _registry_rows(floor)


def test_a_range_below_the_floor_is_projected_and_carries_registry_deadlines(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    envelope = authority_operation.supported_filing_years()
    snapshot = _snapshot(authority_operation, envelope.floor - 1)

    assert snapshot.support.state is OverviewCalendarSupportState.PROJECTED
    assert not snapshot.support.unsupported
    assert _registry_rows(snapshot)


def test_a_year_past_an_open_horizon_is_projected_with_its_deadlines(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    envelope = authority_operation.supported_filing_years()
    snapshot = _snapshot(authority_operation, envelope.horizon + 1)

    assert snapshot.support.state is OverviewCalendarSupportState.PROJECTED
    assert _registry_rows(snapshot)


def test_a_range_across_the_floor_is_projected(authority_operation: PinnedAuthorityOperation) -> None:
    envelope = authority_operation.supported_filing_years()
    across = OverviewCalendarRange(from_date=date(envelope.floor - 1, 1, 1), to_date=date(envelope.floor, 12, 31))

    assert calendar_support_state(across, envelope) is OverviewCalendarSupportState.PROJECTED


def test_a_range_past_a_declared_ceiling_is_projected(authority_operation: PinnedAuthorityOperation) -> None:
    catalogue = authority_operation.supported_filing_years()
    ceiling = TemporalSupportEnvelope(floor=catalogue.floor, horizon=catalogue.horizon, hard_ceiling=catalogue.horizon)

    assert calendar_support_state(_year(catalogue.horizon + 2), ceiling) is OverviewCalendarSupportState.PROJECTED


def test_a_support_state_that_disagrees_with_its_range_is_refused(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    envelope = authority_operation.supported_filing_years()
    data = _snapshot(authority_operation, envelope.horizon).model_dump(mode="python")
    data["support"]["state"] = OverviewCalendarSupportState.BELOW_FLOOR

    with pytest.raises(ValidationError, match="support state"):
        OverviewCalendarSnapshot.model_validate(data)
