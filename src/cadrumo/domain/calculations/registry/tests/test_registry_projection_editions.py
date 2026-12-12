"""A registry projection kept per edition span answers every day as it does when computed on that day.

The per-row ledger and IVA readers ask the same few catalogues for thousands of
dates, so each catalogue keeps one answer per edition span and generation. These
tests check, against the published authority, that each projection resolves no
governed fact beyond the ones it names, and that the kept answer equals the
projection computed afresh on every day of every supported year and of the year
below the support floor, refusals included. The years come from the registry's
own envelope.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import override

import pytest

from cadrumo.domain.calculations.registry import iva_deduction_catalogue as deduction
from cadrumo.domain.calculations.registry import iva_flow_catalogue as flow
from cadrumo.domain.calculations.registry import iva_rate_role_catalogue as rate_role
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.categories import registry as category_registry
from cadrumo.domain.categories import spending_category_catalogue as spending
from cadrumo.domain.iva import lookup
from cadrumo.domain.iva.schema import spanish_eu_member_state

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_RECORDED: list[GovernedFactQuery] = []

#: Declared rates as stored fractions, among them one no schedule declares.
_DECLARED_RATES = tuple(Decimal(text) for text in ("0", "0.02", "0.04", "0.05", "0.075", "0.10", "0.21", "0.37"))


class _RecordingOperation(PinnedAuthorityOperation):
    """The same leased generation, noting every governed fact a projection resolves."""

    @override
    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        _RECORDED.append(query)
        return super().resolve_governed_fact(query)


#: Each kept catalogue: its name, its declared facts, the kept read and the read computed on the day.
_Catalogue = tuple[
    str,
    tuple[str, ...],
    Callable[[date, PinnedAuthorityOperation], object],
    Callable[[date, PinnedAuthorityOperation], object],
]


def _catalogues() -> tuple[_Catalogue, ...]:
    return (
        (
            "spending_category",
            ("categories.profile",),
            lambda on, op: spending.resolve_spending_category_catalogue(effective_date=on, authority=op),
            lambda on, op: spending._resolved_catalogue(effective_date=on, authority=op),
        ),
        (
            "iva_flow",
            ("iva-invoice-classification-catalogue",),
            lambda on, op: flow.resolve_iva_flow_direction_catalogue(effective_date=on, authority=op),
            lambda on, op: flow._resolved_catalogue(effective_date=on, authority=op),
        ),
        (
            "iva_rate_role",
            ("iva-rate-schedule",),
            lambda on, op: rate_role.resolve_iva_rate_role_catalogue(effective_date=on, authority=op),
            lambda on, op: rate_role._resolved_catalogue(effective_date=on, authority=op),
        ),
        (
            "iva_deduction",
            ("iva-deduction-applicability-catalogue",),
            lambda on, op: deduction.resolve_iva_deduction_catalogue(effective_date=on, authority=op),
            lambda on, op: deduction._resolved_catalogue(effective_date=on, authority=op),
        ),
        (
            "declared_rate_kinds",
            lookup.DECLARED_RATE_FACTS,
            lambda on, op: tuple(
                lookup.rate_kinds_for_declared_rate(spanish_eu_member_state(authority=op), rate, on, operation=op)
                for rate in _DECLARED_RATES
            ),
            lambda on, op: tuple(
                _outcome(
                    lambda rate=rate: lookup._declared_rate_kinds(
                        spanish_eu_member_state(authority=op), rate, effective_date=on, authority=op
                    )
                )
                for rate in _DECLARED_RATES
            ),
        ),
    )


def _outcome(answer: Callable[[], object]) -> object:
    """The answer, or the type of the refusal, so a refused day is compared too."""
    try:
        return answer()
    except Exception as refusal:
        return type(refusal)


def _envelope_days(operation: PinnedAuthorityOperation) -> Iterator[date]:
    """Every day of the year below the floor and of each supported year."""
    envelope = operation.supported_filing_years()
    day = date(envelope.floor - 1, 1, 1)
    last = date(envelope.horizon, 12, 31)
    while day <= last:
        yield day
        day += timedelta(days=1)


@pytest.fixture
def recording(operation: PinnedAuthorityOperation) -> Iterator[PinnedAuthorityOperation]:
    recorder = _RecordingOperation(reader=operation.reader, generation=operation.generation)
    with validating_governed_facts(recorder):
        yield recorder


@pytest.mark.parametrize("catalogue", _catalogues(), ids=lambda catalogue: catalogue[0])
def test_a_kept_catalogue_resolves_only_the_facts_it_names(
    recording: PinnedAuthorityOperation, catalogue: _Catalogue
) -> None:
    _name, facts, _kept, on_the_day = catalogue
    envelope = recording.supported_filing_years()
    for year in (envelope.floor - 1, envelope.floor, envelope.horizon):
        _RECORDED.clear()
        _outcome(lambda year=year: on_the_day(date(year, 6, 30), recording))
        assert _RECORDED
        assert {query.fact_id for query in _RECORDED} <= set(facts)


@pytest.mark.parametrize("catalogue", _catalogues(), ids=lambda catalogue: catalogue[0])
def test_a_kept_catalogue_answers_every_day_as_it_does_on_that_day(
    operation: PinnedAuthorityOperation, catalogue: _Catalogue
) -> None:
    _name, _facts, kept, on_the_day = catalogue
    with validating_governed_facts(operation):
        for on in _envelope_days(operation):
            computed = _outcome(lambda on=on: on_the_day(on, operation))
            assert _outcome(lambda on=on: kept(on, operation)) == computed, on


def test_a_category_profile_kept_per_generation_is_the_one_resolved_for_its_year(
    operation: PinnedAuthorityOperation,
) -> None:
    envelope = operation.supported_filing_years()
    with validating_governed_facts(operation):
        categories = spending.spending_category_tokens(
            effective_date=date(envelope.horizon, 12, 31), authority=operation
        )
        for year in range(envelope.floor - 1, envelope.horizon + 1):
            for category in categories:
                computed = _outcome(
                    lambda category=category, year=year: category_registry._materialised_profile(
                        category, year, authority=operation
                    )
                )
                kept = _outcome(
                    lambda category=category, year=year: category_registry.resolve_category_profile(
                        category, year, operation=operation
                    )
                )
                assert kept == computed, (category, year)
