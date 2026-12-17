"""A catalogue kept per edition span answers every day as its direct resolution does.

The IVA category, third-party declaration-role and form-code catalogues are
read for every invoice a Modelo 347 or 349 resolution observes, each on its
own date. Inside a published authority's scope they are kept once per edition
span and generation. These tests check, against the published authority, that
each resolves no fact but the one it is keyed on, and that the kept answer is,
on every edge of every edition span and two days of every month of each
supported year and of the year below the floor, the catalogue a direct
resolution, bypassing the kept answers, gives for that day. The years come from the
registry's own envelope.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import override

import pytest

from cadrumo.domain.calculations.registry import governed_fact_editions as governed_fact_editions_module
from cadrumo.domain.calculations.registry import iva_category_catalogue as iva_category_catalogue_module
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from cadrumo.domain.calculations.registry.form_codes import resolve_form_codes
from cadrumo.domain.calculations.registry.governed_fact_boundary import cache_for_authority
from cadrumo.domain.calculations.registry.governed_fact_editions import governed_fact_edition_span
from cadrumo.domain.calculations.registry.governed_fact_scope import (
    require_governed_fact_authority,
    validating_governed_facts,
)
from cadrumo.domain.calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
from cadrumo.domain.calculations.registry.third_party_declaration_roles import (
    resolve_third_party_declaration_role_catalogue,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_RECORDED: list[GovernedFactQuery] = []

type _Resolve = Callable[[date | None, PinnedAuthorityOperation | None], object]


def _iva_categories(on: date | None, authority: PinnedAuthorityOperation | None) -> object:
    assert on is not None
    return resolve_iva_category_catalogue(
        effective_date=on,
        authority=require_governed_fact_authority(authority, subject="resolve iva category catalogue"),
    )


def _declaration_roles(on: date | None, authority: PinnedAuthorityOperation | None) -> object:
    return resolve_third_party_declaration_role_catalogue(
        effective_date=on,
        authority=require_governed_fact_authority(authority, subject="resolve third party declaration role catalogue"),
    )


def _role_routing(on: date | None, authority: PinnedAuthorityOperation | None) -> object:
    return resolve_form_codes(
        "modelo-role-routing",
        effective_date=on,
        authority=require_governed_fact_authority(authority, subject="resolve form codes"),
    )


def _row_codes(on: date | None, authority: PinnedAuthorityOperation | None) -> object:
    return resolve_form_codes(
        "form-row-codes",
        effective_date=on,
        authority=require_governed_fact_authority(authority, subject="resolve form codes"),
    )


_CASES: tuple[tuple[str, str, _Resolve, bool], ...] = (
    ("iva_categories", "iva-category-component-catalogue", _iva_categories, False),
    ("declaration_roles", "third-party-declaration-role-catalogue", _declaration_roles, True),
    ("role_routing", "modelo-role-routing", _role_routing, True),
    ("row_codes", "form-row-codes", _row_codes, True),
)


class _RecordingOperation(PinnedAuthorityOperation):
    """The same leased generation, noting every governed fact a resolution reads."""

    @override
    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        _RECORDED.append(query)
        return super().resolve_governed_fact(query)


def _outcome(answer: Callable[[], object]) -> object:
    """The answer, or the type of the refusal, so a refused day is compared too."""
    try:
        return answer()
    except Exception as refusal:
        return type(refusal)


def _checked_days(operation: PinnedAuthorityOperation, fact_id: str) -> tuple[date, ...]:
    """Both ends of every edition span, and two days of every month, in each year the checks cover."""
    envelope = operation.supported_filing_years()
    days: set[date] = set()
    for year in range(envelope.floor - 1, envelope.horizon + 1):
        day = date(year, 1, 1)
        while day.year == year:
            span = governed_fact_edition_span(operation, (fact_id,), day)
            assert span is not None
            days.update((span.first, span.last))
            day = span.last + timedelta(days=1)
        days.update(date(year, month, dom) for month in range(1, 13) for dom in (1, 15))
    return tuple(sorted(days))


@pytest.fixture
def recording(operation: PinnedAuthorityOperation) -> Iterator[PinnedAuthorityOperation]:
    yield _RecordingOperation(reader=operation.reader, generation=operation.generation)


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case[0])
def test_a_kept_catalogue_resolves_only_the_fact_it_is_kept_by(
    recording: PinnedAuthorityOperation,
    case: tuple[str, str, _Resolve, bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(governed_fact_editions_module, "_ANSWERS", {})
    # The category projection is shared by logical generation, so an earlier read of the same day
    # would answer the recording incarnation without it reading the fact.
    monkeypatch.setattr(
        iva_category_catalogue_module,
        "_scoped_catalogue",
        cache_for_authority(maxsize=64)(inspect.unwrap(iva_category_catalogue_module._scoped_catalogue)),
    )
    _name, fact_id, resolve, _undated = case
    envelope = recording.supported_filing_years()
    for year in (envelope.floor - 1, envelope.floor, envelope.horizon):
        _RECORDED.clear()
        _outcome(lambda year=year: resolve(date(year, 6, 30), recording))
        assert _RECORDED, "the direct resolution must read the fact, or this check proves nothing"
        assert {query.fact_id for query in _RECORDED} == {fact_id}


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case[0])
def test_a_kept_catalogue_answers_every_day_as_its_direct_resolution(
    operation: PinnedAuthorityOperation, case: tuple[str, str, _Resolve, bool]
) -> None:
    _name, fact_id, resolve, undated = case
    days: tuple[date | None, ...] = (*_checked_days(operation, fact_id), *((None,) if undated else ()))
    # Another incarnation of the same generation is not the scope, so it resolves each day directly.
    direct = PinnedAuthorityOperation(reader=operation.reader, generation=operation.generation)
    expected = {on: _outcome(lambda on=on: resolve(on, direct)) for on in days}
    assert sum(not isinstance(answer, type) for answer in expected.values()) > len(days) // 2
    with validating_governed_facts(operation):
        for _pass in range(2):
            for on in days:
                assert _outcome(lambda on=on: resolve(on, None)) == expected[on], on
