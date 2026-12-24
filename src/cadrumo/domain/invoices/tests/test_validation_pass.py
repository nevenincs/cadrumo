"""The invoice validation pass answers a question once, and only within its bounds.

These tests isolate the memo's own logic, so the governed-fact authorities are
minimal stand-ins: what is under test is which answers the pass reuses, not
what any authority resolves.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Final

import pytest

from ....core.time.clock import frozen_clock, today_madrid
from ...calculations.registry.facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from ...calculations.registry.governed_fact_boundary import GovernedValidationMemo
from ...calculations.registry.schema_references import TemporalSupportEnvelope
from ..validation_pass import answer_once, invoice_validation_pass

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


class _Authority:
    """A distinct governed-fact source; the memo only ever compares identities."""

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        raise AssertionError(f"the memo must never resolve a fact itself: {query!r}")

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        raise AssertionError("the memo must never read the support envelope")


class _Counter:
    """A deterministic projection that records how often it was asked."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def __call__(self, slot: str, on: date) -> tuple[str, date]:
        self.calls.append((slot, on))
        return slot, on


_ON: Final = date(2024, 12, 31)


def test_outside_a_pass_every_question_is_asked() -> None:
    counter = _Counter()
    authority = _Authority()
    answer_once(counter, "RATE_2", _ON, authority=authority)
    answer_once(counter, "RATE_2", _ON, authority=authority)

    assert len(counter.calls) == 2


def test_with_a_memo_for_another_authority_every_question_is_asked() -> None:
    counter = _Counter()
    authority = _Authority()
    other_memo = GovernedValidationMemo(_Authority())
    answer_once(counter, "RATE_2", _ON, authority=authority, memo=other_memo)
    answer_once(counter, "RATE_2", _ON, authority=authority, memo=other_memo)

    assert len(counter.calls) == 2


def test_inside_a_pass_an_identical_question_is_answered_once() -> None:
    counter = _Counter()
    authority = _Authority()
    with invoice_validation_pass(authority) as memo:
        first = answer_once(counter, "RATE_2", _ON, authority=authority, memo=memo)
        second = answer_once(counter, "RATE_2", _ON, authority=authority, memo=memo)

    assert first == second == ("RATE_2", _ON)
    assert counter.calls == [("RATE_2", _ON)]


def test_a_different_date_or_argument_is_a_different_question() -> None:
    counter = _Counter()
    authority = _Authority()
    with invoice_validation_pass(authority) as memo:
        answer_once(counter, "RATE_2", _ON, authority=authority, memo=memo)
        answer_once(counter, "RATE_2", date(2025, 1, 1), authority=authority, memo=memo)
        answer_once(counter, "RATE_7.5", _ON, authority=authority, memo=memo)
        answer_once(counter, slot="RATE_2", on=_ON, authority=authority, memo=memo)

    assert counter.calls == [("RATE_2", _ON), ("RATE_2", date(2025, 1, 1)), ("RATE_7.5", _ON), ("RATE_2", _ON)]


def test_an_answer_is_never_served_under_another_authority() -> None:
    counter = _Counter()
    first, second = _Authority(), _Authority()
    with invoice_validation_pass(first) as memo:
        answer_once(counter, "RATE_2", _ON, authority=first, memo=memo)
        answer_once(counter, "RATE_2", _ON, authority=second, memo=memo)
        answer_once(counter, "RATE_2", _ON, authority=first, memo=memo)

    assert len(counter.calls) == 2


def test_nothing_is_kept_across_separate_passes_while_an_inherited_memo_reuses() -> None:
    counter = _Counter()
    authority = _Authority()
    with invoice_validation_pass(authority) as first_memo:
        with invoice_validation_pass(authority, memo=first_memo) as inner_memo:
            assert inner_memo is first_memo
            answer_once(counter, "RATE_2", _ON, authority=authority, memo=inner_memo)
        answer_once(counter, "RATE_2", _ON, authority=authority, memo=first_memo)
    with invoice_validation_pass(authority) as second_memo:
        answer_once(counter, "RATE_2", _ON, authority=authority, memo=second_memo)

    assert len(counter.calls) == 2


def test_a_pass_straddling_midnight_asks_again() -> None:
    """Projections defaulting to today must not reuse yesterday's answer."""
    counter = _Counter()
    authority = _Authority()
    with invoice_validation_pass(authority) as memo:
        with frozen_clock(datetime(2026, 3, 1, 22, 30, tzinfo=UTC)):
            answer_once(counter, "RATE_21", _ON, authority=authority, memo=memo)
        with frozen_clock(datetime(2026, 3, 1, 23, 30, tzinfo=UTC)):
            answer_once(counter, "RATE_21", _ON, authority=authority, memo=memo)

    assert len(counter.calls) == 2


def test_a_pass_reads_the_madrid_day_of_every_instant_it_is_asked_at() -> None:
    """Holding the day within an hour never holds it over a midnight, in summer, in winter or going back."""
    days: list[date] = []

    def day_asked() -> int:
        days.append(today_madrid())
        return len(days)

    authority = _Authority()
    instants = [
        datetime(_ON.year, month, day, hour, minute, 59, tzinfo=UTC)
        # Every day of the last weeks of March and October, one of which moves the clock.
        for month, day in ((1, 31), (7, 31), *((month, day) for month in (3, 10) for day in range(24, 32)))
        for hour in (0, 1, 21, 22, 23)
        for minute in (0, 59)
    ]
    with invoice_validation_pass(authority) as memo:
        for instant in (*instants, *reversed(instants)):
            with frozen_clock(instant):
                answer = answer_once(day_asked, authority=authority, memo=memo)
                assert days[answer - 1] == today_madrid()


def test_a_refusal_is_raised_afresh_every_time() -> None:
    attempts: list[str] = []

    def refuse(slot: str) -> str:
        attempts.append(slot)
        raise ValueError(f"{slot} refused attempt {len(attempts)}")

    authority = _Authority()
    with invoice_validation_pass(authority) as memo:
        with pytest.raises(ValueError, match="attempt 1"):
            answer_once(refuse, "RATE_2", authority=authority, memo=memo)
        with pytest.raises(ValueError, match="attempt 2"):
            answer_once(refuse, "RATE_2", authority=authority, memo=memo)

    assert attempts == ["RATE_2", "RATE_2"]
