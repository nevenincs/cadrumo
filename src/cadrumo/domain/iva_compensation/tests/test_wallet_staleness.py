"""A wallet's staleness is counted in Madrid business days, so it holds for a whole Spanish day.

A served form is remembered per Madrid date. Measuring the wallet's age on the
instants let the verdict change between the morning and the evening of one
date while the remembered form still said the opposite.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from ....core.errors.hierarchy import CoreValidationError
from ....core.time.clock import MADRID_TZ, today_madrid
from ..reconciliation import DEFAULT_MAX_WALLET_AGE_DAYS, is_wallet_stale

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_LIMIT = DEFAULT_MAX_WALLET_AGE_DAYS


def _madrid(day: date, clock: time) -> datetime:
    """The UTC instant of a Madrid wall-clock reading on ``day``."""
    return datetime.combine(day, clock, tzinfo=MADRID_TZ).astimezone(UTC)


def test_every_instant_of_one_madrid_day_gives_the_same_staleness() -> None:
    """Captured one evening, read early and late on the limit's last day: both fresh."""
    captured_day = today_madrid()
    deciding_day = captured_day + timedelta(days=_LIMIT)
    # Hours of margin on both sides, so a summer-time change between the readings cannot close them.
    captured = _madrid(captured_day, time(20, 0))
    early = _madrid(deciding_day, time(0, 15))
    late = _madrid(deciding_day, time(23, 45))

    # The early reading falls on the previous UTC date; only the Madrid date joins them.
    assert early.date() != late.date()
    assert late - captured > timedelta(days=_LIMIT) > early - captured
    assert is_wallet_stale(captured, early, _LIMIT) is False
    assert is_wallet_stale(captured, late, _LIMIT) is False


def test_the_madrid_date_change_moves_the_age_by_exactly_one_day() -> None:
    """The last instant of the limit's last day is fresh; the first of the next day is one day older."""
    captured_day = today_madrid()
    captured = _madrid(captured_day, time(9, 0))
    last_day = captured_day + timedelta(days=_LIMIT)
    last_instant = _madrid(last_day, time(23, 59, 59, 999999))
    first_instant = _madrid(last_day + timedelta(days=1), time(0, 0))

    assert first_instant - last_instant == timedelta(microseconds=1)
    assert is_wallet_stale(captured, last_instant, _LIMIT) is False
    assert is_wallet_stale(captured, last_instant, _LIMIT - 1) is True
    assert is_wallet_stale(captured, first_instant, _LIMIT) is True
    assert is_wallet_stale(captured, first_instant, _LIMIT + 1) is False


def test_a_naive_reading_names_no_instant_and_is_refused() -> None:
    captured = _madrid(today_madrid(), time(9, 0))

    with pytest.raises(CoreValidationError):
        is_wallet_stale(captured, captured.replace(tzinfo=None), _LIMIT)
