"""A row the reader took but the ledger refuses is named by its row and field, never refused anonymously.

A statement row can read as a movement and still not be one the ledger holds,
for example when its euro value is not its amount at its exchange rate. Such a
row used to escape the import as a bare validation error, so the whole file was
refused as "has a movement that is not a valid transaction" with no row, field
or reason. Every row is tried, then the statement is refused once, naming each.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import override

import pytest

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.currency.models import CurrencyNormalizationStatus, MonetaryAmount, NormalizedAmount
from ....domain.currency.service import CurrencyNormalizationService
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...tests.parsed_ledger_row_support import ParsedLedgerRowFake
from ..actions_import import evaluate_import_rows
from ..import_finding_words import row_finding_words
from ..import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


class _RateDisagreeingWithItsEuros(CurrencyNormalizationService):
    """A conversion whose euro figure is not the amount at the rate it states."""

    @override
    def normalize(self, amount: MonetaryAmount, rate_date: date) -> NormalizedAmount:
        return NormalizedAmount(
            original=amount,
            eur_amount=amount.amount * Decimal(2),
            status=CurrencyNormalizationStatus.NORMALIZED,
            rate=Decimal("0.5"),
            rate_source="unit",
            rate_date=rate_date,
        )


_YEAR = filing_year_envelope().horizon


def _row(row: int, currency: str) -> ParsedLedgerRowFake:
    raw = RawTransaction(
        provider_transaction_id=f"row-{row}",
        booked_date=date(_YEAR, 4, 5),
        value_date=date(_YEAR, 4, 5),
        amount=Decimal("10.00"),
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


def test_a_row_the_ledger_refuses_is_named_by_row_and_field_and_the_rest_are_counted() -> None:
    """The foreign-currency row whose euros disagree with its rate is named; the euro row counts as valid."""
    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        evaluate_import_rows(
            bucket_id="preview",
            catalogue=TransactionCatalogue(),
            parsed_rows=(_row(2, "EUR"), _row(3, "USD")),
            currency_normalizer=_RateDisagreeingWithItsEuros(),
        )

    assert refused.value.findings == (
        LedgerImportRowFinding(row=3, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.INVALID),
    )
    assert refused.value.valid_row_count == 1


def test_a_refused_row_with_a_field_says_which_field_the_ledger_does_not_accept() -> None:
    """The words name the row and the field, not only that the row is invalid."""
    finding = LedgerImportRowFinding(row=3, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.INVALID)
    anonymous = LedgerImportRowFinding(row=3, field=None, problem=LedgerImportRowProblem.INVALID)

    words = row_finding_words(finding, locale="en")

    assert words != row_finding_words(anonymous, locale="en")
    assert "3" in words
