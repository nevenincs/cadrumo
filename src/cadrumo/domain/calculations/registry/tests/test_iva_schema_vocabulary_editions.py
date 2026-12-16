"""The cash-accounting vocabulary kept for an edition span is the one each of its days resolves.

The published authority answers through its edition spans; a delegating source
that exposes no fact definitions answers day by day, as every read did before.
Both are asked for both ends of every span, and two days of every month, of
each supported year and of the year below the floor, enumerated from the
registry's own envelope.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pytest

from ..authority import PinnedAuthorityOperation
from ..facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from ..governed_fact_editions import governed_fact_edition_span
from ..iva_cash_accounting_vocabulary import resolve_iva_cash_accounting_catalogue
from ..schema_references import TemporalSupportEnvelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_FACT_ID = "iva-statutory-schema-vocabulary"


@dataclass(frozen=True, slots=True, weakref_slot=True)
class _DayByDay:
    """The same authority, seen through a source that names no edition spans."""

    operation: PinnedAuthorityOperation

    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        return self.operation.resolve_governed_fact(query)

    def supported_filing_years(self) -> TemporalSupportEnvelope:
        return self.operation.supported_filing_years()


def _checked_days(operation: PinnedAuthorityOperation) -> tuple[date, ...]:
    envelope = operation.supported_filing_years()
    days: set[date] = set()
    for year in range(envelope.floor - 1, envelope.horizon + 1):
        day = date(year, 1, 1)
        while day.year == year:
            span = governed_fact_edition_span(operation, (_FACT_ID,), day)
            assert span is not None
            days.update((span.first, span.last))
            day = span.last + timedelta(days=1)
        days.update(date(year, month, dom) for month in range(1, 13) for dom in (1, 15))
    return tuple(sorted(days))


def test_every_day_reads_the_vocabulary_its_own_resolution_gives(operation: PinnedAuthorityOperation) -> None:
    day_by_day = _DayByDay(operation)
    for on in _checked_days(operation):
        by_edition = resolve_iva_cash_accounting_catalogue(effective_date=on, authority=operation)
        by_day = resolve_iva_cash_accounting_catalogue(effective_date=on, authority=day_by_day)
        assert by_edition == by_day, on
