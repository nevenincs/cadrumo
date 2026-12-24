"""A foreign-currency row with no euro value is imported and named, with the currency and the cause.

A preview of a statement in several currencies used to fail whole when the rate
authority did not answer, so none of its rows was counted. A preview names those
rows instead; an import still refuses, since a row stored unconverted for want of
an answer would look like one whose rate was never published.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.currency.errors import ExchangeRateProviderError
from ....domain.currency.models import EurRateLookup, EurRateLookupStatus
from ....domain.currency.service import CurrencyNormalizationService
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...tests.parsed_ledger_row_support import ParsedLedgerRowFake, stored_import_keys_holding
from ..actions_import import evaluate_import_rows
from ..import_finding_words import rows_without_rate_words
from ..models import LedgerImportRateProblem, LedgerImportRowWithoutRate

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon


class _Rates:
    """A rate authority that publishes USD, misses GBP dates, knows no XXA and does not answer for HUF."""

    rate_source_id = "unit"

    def __init__(self) -> None:
        self.read: list[tuple[tuple[str, date], ...]] = []
        self.unanswered = 0

    def read_ahead(self, lookups: Iterable[tuple[str, date]]) -> None:
        self.read.append(tuple(lookups))

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        if currency == "HUF":
            self.unanswered += 1
            raise ExchangeRateProviderError("unreachable")
        status = {
            "USD": EurRateLookupStatus.FOUND,
            "GBP": EurRateLookupStatus.MISSING_RATE,
            "XXA": EurRateLookupStatus.UNSUPPORTED_CURRENCY,
        }[currency]
        found = status is EurRateLookupStatus.FOUND
        return EurRateLookup(
            status=status,
            rate_date=rate_date,
            source=self.rate_source_id,
            rate=Decimal("0.5") if found else None,
            observation_date=rate_date if found else None,
        )


def _row(row: int, currency: str, *, year: int = _YEAR) -> ParsedLedgerRowFake:
    raw = RawTransaction(
        provider_transaction_id=f"row-{row}",
        booked_date=date(year, 4, 5),
        value_date=date(year, 4, 5),
        amount=Decimal(row),
        currency=currency,
        counterparty="Proveedor SL",
        description=f"Compra {row}",
        provenance=RawProvenance(
            source_path=Path("extracto.csv"),
            source_sha256="a" * 64,
            source_row_index=row,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(_YEAR, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={},
    )
    return ParsedLedgerRowFake(raw=raw, direction=TransactionDirection.OUTGOING)


def test_a_preview_counts_every_row_and_names_each_one_without_a_rate_by_its_cause() -> None:
    rates = _Rates()
    rows = tuple(_row(index + 2, code) for index, code in enumerate(("EUR", "USD", "GBP", "XXA", "HUF", "HUF")))

    plan = evaluate_import_rows(
        bucket_id="preview",
        stored=stored_import_keys_holding(()),
        parsed_rows=rows,
        currency_normalizer=CurrencyNormalizationService(rates),
        name_unreachable_rates=True,
    )

    assert len(plan.imported) == len(rows)
    assert [(item.row, item.currency, item.problem) for item in plan.rows_without_rate] == [
        (4, "GBP", LedgerImportRateProblem.NO_PUBLISHED_RATE),
        (5, "XXA", LedgerImportRateProblem.UNSUPPORTED_CURRENCY),
        (6, "HUF", LedgerImportRateProblem.PROVIDER_UNREACHABLE),
        (7, "HUF", LedgerImportRateProblem.PROVIDER_UNREACHABLE),
    ]
    assert [item.value_in_eur for item in plan.imported] == [None, Decimal("1.50"), None, None, None, None]
    # A currency the authority did not answer for is not asked for again, row after row.
    assert rates.unanswered == 1


def test_an_import_refuses_when_the_rate_authority_does_not_answer() -> None:
    with pytest.raises(ExchangeRateProviderError):
        evaluate_import_rows(
            bucket_id="preview",
            stored=stored_import_keys_holding(()),
            parsed_rows=(_row(2, "HUF"),),
            currency_normalizer=CurrencyNormalizationService(_Rates()),
        )


def test_a_statement_over_several_years_reads_every_rate_it_needs_together_and_once() -> None:
    rates = _Rates()

    evaluate_import_rows(
        bucket_id="preview",
        stored=stored_import_keys_holding(()),
        parsed_rows=(_row(2, "USD"), _row(3, "USD", year=_YEAR - 2), _row(4, "EUR"), _row(5, "GBP")),
        currency_normalizer=CurrencyNormalizationService(rates),
    )

    assert rates.read == [(("GBP", date(_YEAR, 4, 5)), ("USD", date(_YEAR - 2, 4, 5)), ("USD", date(_YEAR, 4, 5)))]


def test_a_row_the_ledger_already_holds_has_no_rate_read_ahead() -> None:
    stored_row = _row(3, "USD", year=_YEAR - 2)
    (stored,) = evaluate_import_rows(
        bucket_id="preview",
        stored=stored_import_keys_holding(()),
        parsed_rows=(stored_row,),
        currency_normalizer=CurrencyNormalizationService(_Rates()),
    ).imported
    rates = _Rates()

    plan = evaluate_import_rows(
        bucket_id="preview",
        stored=stored_import_keys_holding((stored,)),
        parsed_rows=(_row(2, "USD"), stored_row, _row(5, "GBP")),
        currency_normalizer=CurrencyNormalizationService(rates),
    )

    assert [item.raw.provenance.source_row_index for item in plan.imported] == [2, 5]
    assert len(plan.skipped_refs) == 1
    assert rates.read == [(("GBP", date(_YEAR, 4, 5)), ("USD", date(_YEAR, 4, 5)))]


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_each_currency_and_cause_is_worded_once_with_its_row_count(language: OutputLanguage) -> None:
    row: Callable[..., LedgerImportRowWithoutRate] = LedgerImportRowWithoutRate
    words = rows_without_rate_words(
        (
            *(row(row=index, currency="GBP", problem=LedgerImportRateProblem.NO_PUBLISHED_RATE) for index in (2, 3, 4)),
            *(row(row=5, currency="HUF", problem=problem) for problem in LedgerImportRateProblem),
        ),
        locale=language.value,
    )

    assert len(words) == len(set(words)) == 1 + len(LedgerImportRateProblem)
    assert "GBP" in words[0]
    assert "3" in words[0]
    assert all("HUF" in sentence and "1" in sentence for sentence in words[1:])
