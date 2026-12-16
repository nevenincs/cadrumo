"""An answer kept for an edition span is the answer the projection gives on every day of it.

Each projection the invoice validation pass memoises per edition names the
governed facts it reads. These tests check both halves of that claim against
the published authority: the projection resolves no fact it did not name, and
the pass returns, for every checked day of every supported year and of the
year below the support floor, exactly what the projection computes on that
day by itself. The years come from the registry's own envelope.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import override

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.facts.resolution import GovernedFactQuery, ResolvedGovernedFact
from cadrumo.domain.calculations.registry.governed_fact_editions import governed_fact_edition_span
from cadrumo.domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from cadrumo.domain.calculations.registry.iva_category_catalogue import require_iva_category
from cadrumo.domain.calculations.registry.rectification_windows import resolve_rectification_period_windows
from cadrumo.domain.invoices import models as invoice_models
from cadrumo.domain.invoices import payload_normalisation
from cadrumo.domain.invoices.enums import (
    INVOICE_LEGAL_CLASSIFICATION_FACTS,
    IVA_RATE_SLOT_FACTS,
    IvaRate,
    invoice_class_rectificativa,
    invoice_legal_mention_declarations,
    iva_rate_percentage,
    iva_rate_slot_is_published,
)
from cadrumo.domain.invoices.validation_pass import answer_once_per_edition, invoice_validation_pass

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_RECORDED: list[GovernedFactQuery] = []


class _RecordingOperation(PinnedAuthorityOperation):
    """The same leased generation, noting every governed fact a projection resolves."""

    @override
    def resolve_governed_fact(self, query: GovernedFactQuery) -> ResolvedGovernedFact:
        _RECORDED.append(query)
        return super().resolve_governed_fact(query)


def _cases() -> tuple[tuple[str, tuple[str, ...], Callable[..., object], tuple[object, ...], bool], ...]:
    """Each memoised projection: its name, declared facts, callable, leading arguments, date as keyword."""
    rate = IvaRate.from_registry("RATE_21")
    return (
        ("rate_percentage", IVA_RATE_SLOT_FACTS, iva_rate_percentage, (rate,), False),
        ("rate_published", IVA_RATE_SLOT_FACTS, iva_rate_slot_is_published, (rate,), False),
        ("iva_category", invoice_models.IVA_CATEGORY_FACTS, require_iva_category, ("intra_community_supply",), True),
        (
            "simplificada_tax_id",
            invoice_models.SIMPLIFICADA_TAX_ID_FACTS,
            invoice_models.simplificada_mandatory_tax_id_categories,
            (),
            True,
        ),
        (
            "legal_classification",
            INVOICE_LEGAL_CLASSIFICATION_FACTS,
            resolve_invoice_legal_classification_catalogue,
            (),
            True,
        ),
        (
            "rectificativa_class",
            INVOICE_LEGAL_CLASSIFICATION_FACTS,
            invoice_class_rectificativa,
            (),
            True,
        ),
        (
            "rectification_windows",
            invoice_models.RECTIFICATION_WINDOW_FACTS,
            resolve_rectification_period_windows,
            (),
            True,
        ),
        (
            "legal_mentions",
            payload_normalisation.LEGAL_MENTION_FACTS,
            invoice_legal_mention_declarations,
            (),
            False,
        ),
    )


def _call(
    projection: Callable[..., object],
    leading: tuple[object, ...],
    on: date,
    *,
    keyword: bool,
    authority: PinnedAuthorityOperation,
) -> object:
    return (
        projection(*leading, effective_date=on, authority=authority)
        if keyword
        else projection(*leading, on, authority=authority)
    )


def _outcome(answer: Callable[[], object]) -> object:
    """The answer, or the type of the refusal, so a refused day is compared too."""
    try:
        return answer()
    except Exception as refusal:
        return type(refusal)


@pytest.fixture
def recording(operation: PinnedAuthorityOperation) -> Iterator[PinnedAuthorityOperation]:
    yield _RecordingOperation(reader=operation.reader, generation=operation.generation)


def _checked_days(operation: PinnedAuthorityOperation, facts: tuple[str, ...]) -> tuple[date, ...]:
    """Both ends of every edition span, and two days of every month, in each year the checks cover."""
    envelope = operation.supported_filing_years()
    days: set[date] = set()
    for year in range(envelope.floor - 1, envelope.horizon + 1):
        day = date(year, 1, 1)
        while day.year == year:
            span = governed_fact_edition_span(operation, facts, day)
            assert span is not None
            days.update((span.first, span.last))
            day = span.last + timedelta(days=1)
        days.update(date(year, month, dom) for month in range(1, 13) for dom in (1, 15))
    return tuple(sorted(days))


@pytest.mark.parametrize("case", _cases(), ids=lambda case: case[0])
def test_a_projection_resolves_only_the_facts_it_names(
    recording: PinnedAuthorityOperation,
    case: tuple[str, tuple[str, ...], Callable[..., object], tuple[object, ...], bool],
) -> None:
    _name, facts, projection, leading, keyword = case
    envelope = recording.supported_filing_years()
    with invoice_validation_pass(recording):
        for year in (envelope.floor - 1, envelope.floor, envelope.horizon):
            _RECORDED.clear()
            _call(projection, leading, date(year, 6, 30), keyword=keyword, authority=recording)
            assert {query.fact_id for query in _RECORDED} <= set(facts)


@pytest.mark.parametrize("case", _cases(), ids=lambda case: case[0])
def test_the_pass_answers_every_day_as_the_projection_does(
    operation: PinnedAuthorityOperation,
    case: tuple[str, tuple[str, ...], Callable[..., object], tuple[object, ...], bool],
) -> None:
    _name, facts, projection, leading, keyword = case
    days = _checked_days(operation, facts)
    with invoice_validation_pass(operation):
        expected = {
            on: _outcome(lambda on=on: _call(projection, leading, on, keyword=keyword, authority=operation))
            for on in days
        }
    with invoice_validation_pass(operation) as memo:
        for on in days:
            answered = _outcome(
                lambda on=on: (
                    answer_once_per_edition(
                        facts, projection, *leading, effective_date=on, authority=operation, memo=memo
                    )
                    if keyword
                    else answer_once_per_edition(facts, projection, *leading, on, authority=operation, memo=memo)
                )
            )
            assert answered == expected[on], on


def test_a_span_holds_its_day_and_stays_inside_one_year(operation: PinnedAuthorityOperation) -> None:
    envelope = operation.supported_filing_years()
    for year in range(envelope.floor - 1, envelope.horizon + 1):
        for on in (date(year, 1, 1), date(year, 7, 1), date(year, 12, 31)):
            span = governed_fact_edition_span(operation, IVA_RATE_SLOT_FACTS, on)
            assert span is not None
            assert span.holds(on)
            assert span.first.year == span.last.year == year


@pytest.mark.parametrize("field", sorted(payload_normalisation.DATED_FIELD_FACTS))
def test_a_dated_field_coercion_resolves_only_the_facts_it_names(
    recording: PinnedAuthorityOperation, field: str
) -> None:
    envelope = recording.supported_filing_years()
    facts = payload_normalisation.DATED_FIELD_FACTS[field]
    with invoice_validation_pass(recording) as memo:
        for year in (envelope.floor - 1, envelope.horizon):
            _RECORDED.clear()
            _outcome(
                lambda year=year: payload_normalisation.normalise_invoice_enum_fields(
                    {"issued_at": date(year, 6, 30), field: "not-a-registry-token"},
                    authority=recording,
                    memo=memo,
                )
            )
            # The IVA category and invoice legal-classification catalogues are kept per edition and
            # generation, so once an earlier read of this generation warmed them the coercion reads no
            # fact here; the facts those catalogues read are checked by the registry's catalogue tests.
            assert _RECORDED or field == "iva_category" or facts == INVOICE_LEGAL_CLASSIFICATION_FACTS
            assert {query.fact_id for query in _RECORDED} <= set(facts)


@pytest.mark.parametrize(
    "name",
    [
        "invoice_class_ordinaria",
        "invoice_class_simplificada",
        "invoice_class_rectificativa",
        "operation_performed_role",
        "advance_payment_received_role",
    ],
)
def test_a_classification_word_kept_per_edition_is_the_registry_answer_of_each_day(
    operation: PinnedAuthorityOperation, name: str
) -> None:
    from cadrumo.domain.calculations.registry import invoice_legal_classification
    from cadrumo.domain.invoices import enums

    kept = getattr(enums, name)
    resolved = getattr(invoice_legal_classification, name)
    # Undated, the word is every edition's inside the support envelope.
    assert _outcome(lambda: kept(effective_date=None, authority=operation)) == _outcome(
        lambda: resolved(effective_date=None, authority=operation)
    )
    for on in _checked_days(operation, enums.INVOICE_LEGAL_CLASSIFICATION_FACTS):
        assert _outcome(lambda on=on: kept(effective_date=on, authority=operation)) == _outcome(
            lambda on=on: resolved(effective_date=on, authority=operation)
        ), on
