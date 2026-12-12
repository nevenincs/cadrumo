"""Calendars of one taxpayer that share their judgements equal those that do not, and judge each thing once."""

from __future__ import annotations

import sys
from datetime import date
from types import FrameType

import pytest

from ....core.time.clock import today_madrid
from ....domain.calculations.registry import applicability
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.deadlines.engine import DeadlineEngine
from ..calendar import CalendarJudgementShare, build_overview_calendar
from ..calendar_models import OverviewCalendar, OverviewCalendarRange
from .calendar_test_support import profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _range(today: date) -> OverviewCalendarRange:
    return OverviewCalendarRange(from_date=date(today.year - 1, 1, 1), to_date=date(today.year, 12, 31))


def _calendar(
    operation: PinnedAuthorityOperation, *, show_suppressed: bool, share: CalendarJudgementShare | None
) -> OverviewCalendar:
    today = today_madrid()
    with validating_governed_facts(operation):
        return build_overview_calendar(
            profile(),
            _range(today),
            operation=operation,
            today=today,
            show_suppressed=show_suppressed,
            include_started_periods=True,
            share=share,
        )


def _judgements_during(build: object) -> tuple[int, int]:
    """Count the applicability verdicts and yearly schedules ``build`` derives on this thread."""
    verdicts = applicability.derive_modelo_applicability.__code__
    schedules = DeadlineEngine.compute.__code__
    counted = [0, 0]
    previous = sys.getprofile()

    def observe(frame: FrameType, event: str, arg: object) -> None:
        del arg
        if event == "call":
            if frame.f_code is verdicts:
                counted[0] += 1
            elif frame.f_code is schedules:
                counted[1] += 1

    sys.setprofile(observe)
    try:
        assert callable(build)
        build()
    finally:
        sys.setprofile(previous)
    return counted[0], counted[1]


def test_shared_calendars_equal_unshared_ones(operation: PinnedAuthorityOperation) -> None:
    share = CalendarJudgementShare()
    shared = (
        _calendar(operation, show_suppressed=False, share=share),
        _calendar(operation, show_suppressed=True, share=share),
    )
    alone = (
        _calendar(operation, show_suppressed=False, share=None),
        _calendar(operation, show_suppressed=True, share=None),
    )

    for kept, own in zip(shared, alone, strict=True):
        assert kept.model_dump(exclude={"generated_at"}) == own.model_dump(exclude={"generated_at"})
    assert shared[1].entries
    assert share.schedules and share.applicability


def test_a_second_calendar_of_the_share_judges_nothing_again(operation: PinnedAuthorityOperation) -> None:
    share = CalendarJudgementShare()
    first = _judgements_during(lambda: _calendar(operation, show_suppressed=False, share=share))
    second = _judgements_during(lambda: _calendar(operation, show_suppressed=True, share=share))

    assert first[0] > 0 and first[1] > 0
    assert second == (0, 0), second
