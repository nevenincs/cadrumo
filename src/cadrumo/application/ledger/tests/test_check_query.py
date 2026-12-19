"""The readiness conjunction, and the periods a sweep actually covers.

Readiness draws on two independent sources, and the case that matters is the
one where they disagree: a ledger with no preflight issue but a one-sided
invoice link is NOT ready, because the two catalogues disagree about a fact a
filing would rest on. That conjunction was stated three times in the CLI verb
with three different spellings, so nothing held the branches together.

The year derivation is the other decision covered here. A sweep over years the
ledger does not span would report on nothing; a sweep that misses a year would
declare a ledger ready without looking at part of it. Each year is read through
its own window, never the whole ledger at once.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import override

import pytest

from ....core.errors.hierarchy import InternalInvariantError
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..check_query import LedgerCheckV1, ledger_check_years, read_ledger_check
from .in_memory_plain_counts import InMemoryPlainCounts

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "66666666-6666-4666-8666-666666666666"


def _transaction(
    *,
    provider_id: str,
    booked: date,
    classification: BusinessClassification = BusinessClassification.PERSONAL,
) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked,
        value_date=None,
        amount=Decimal("10.00"),
        currency="EUR",
        counterparty="Supplier SL",
        description="office supplies",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="test",
        ),
        raw_fields={},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            # PERSONAL by default: a deductible BUSINESS row without a
            # category legitimately raises preflight issues, which would
            # make "links are the only cause" untestable.
            "business_classification": classification,
            "source_jurisdiction": "ES",
            "group_label": None,
            "created_at": datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
            "modified_at": datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
        }
    )


class _InvoiceReader:
    """Inward fake for the application-owned invoice read capability."""

    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self._catalogue = catalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


class _Ledger(InMemoryPlainCounts):
    """A ledger held in memory that records the windows the check reads its rows through."""

    def __init__(self, *transactions: Transaction) -> None:
        self._rows = transactions
        self.windows: list[tuple[date, date]] = []

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue.from_transactions(self._rows, authority=operation)

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (row for row in self._rows if row.transaction_id in named), authority=operation
        )

    @override
    def transaction_ids_in_window(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> tuple[str, ...]:
        self.windows.append((start, end))
        return super().transaction_ids_in_window(start, end, operation=operation)


def _read_ports(ledger: _Ledger, *, invoices: InvoiceCatalogue | None = None) -> InvoiceCatalogueReadPorts:
    return InvoiceCatalogueReadPorts(
        invoice_reader=_InvoiceReader(invoices if invoices is not None else InvoiceCatalogue()),
        transaction_reader=ledger,
    )


def _one_sided_link_row() -> Transaction:
    """A personal row citing an invoice the invoice catalogue does not hold."""
    return _transaction(provider_id="link", booked=date(2024, 4, 10)).model_copy(update={"invoice_id": "inv-1"})


def _invoice_citing_a_missing_row() -> InvoiceCatalogue:
    """An invoice linked to a transaction the ledger does not hold."""
    invoice = Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "INV-ONE-SIDED",
            "issued_at": date(2024, 4, 1),
            "counterparty_name": "Cliente SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": Decimal("100.00"),
            "iva_total": Decimal("21.00"),
            "grand_total": Decimal("121.00"),
            "currency": "EUR",
            "lines": (
                InvoiceLine(
                    description="Consultoria",
                    quantity=Decimal("1"),
                    unit_price=Decimal("100.00"),
                    subtotal=Decimal("100.00"),
                    iva_rate=IvaRate.from_registry("RATE_21"),
                    iva_amount=Decimal("21.00"),
                ),
            ),
            "payment_status": PaymentStatus.PAID,
            "linked_transaction_ids": ("a" * 64,),
        },
    )
    return InvoiceCatalogue(invoices={invoice.invoice_id: invoice})


def _horizon(operation: PinnedAuthorityOperation) -> int:
    """The newest filing year the pinned authority supports; the years below are read from it, not written."""
    return operation.supported_filing_years().horizon


def _check(
    ledger: _Ledger,
    operation: PinnedAuthorityOperation,
    *,
    invoices: InvoiceCatalogue | None = None,
    period: Period | None = None,
) -> LedgerCheckV1:
    return read_ledger_check(
        bucket_id=_BUCKET,
        ports=_read_ports(ledger, invoices=invoices),
        profile_record=None,
        operation=operation,
        period=period,
        state_tally_reader=ledger,
    )


def test_the_years_swept_come_from_the_tally_not_the_calendar(operation: PinnedAuthorityOperation) -> None:
    """A sweep must cover exactly the years the ledger holds rows in."""
    ledger = _Ledger(
        _transaction(provider_id="a", booked=date(2023, 6, 1)),
        _transaction(provider_id="b", booked=date(2025, 2, 3)),
        _transaction(provider_id="c", booked=date(2023, 9, 9)),
    )

    assert ledger_check_years(ledger, operation=operation) == (2023, 2025)


def test_an_empty_ledger_spans_no_years(operation: PinnedAuthorityOperation) -> None:
    """Nothing to check is a real state, distinct from a year with no issues."""
    assert ledger_check_years(_Ledger(), operation=operation) == ()


def test_a_check_of_every_period_without_the_plain_tally_is_refused(operation: PinnedAuthorityOperation) -> None:
    """Without the tally the years could only come from reading every row."""
    with pytest.raises(InternalInvariantError):
        ledger_check_years(None, operation=operation)


def test_every_period_is_checked_one_year_at_a_time(operation: PinnedAuthorityOperation) -> None:
    """Each year's rows are read through that year's window and no other."""
    latest = _horizon(operation)
    earlier = latest - 1
    ledger = _Ledger(
        _transaction(provider_id="a", booked=date(earlier, 6, 1)),
        _transaction(provider_id="b", booked=date(latest, 2, 3)),
    )

    check = _check(ledger, operation)

    assert check.periods == (str(earlier), str(latest))
    assert check.checked_transaction_count == 2
    assert ledger.windows == [(date(year, 1, 1), date(year, 12, 31)) for year in (earlier, latest)]


def test_a_clean_ledger_with_no_link_problems_is_ready(operation: PinnedAuthorityOperation) -> None:
    """The baseline both other cases are measured against."""
    check = _check(_Ledger(_transaction(provider_id="a", booked=date(2024, 4, 10))), operation)

    assert check.ready is True
    assert check.link_inconsistencies == ()
    assert check.periods == ("2024",)


def test_a_one_sided_invoice_link_alone_makes_a_ledger_not_ready(operation: PinnedAuthorityOperation) -> None:
    """The conjunction's load-bearing half: links can block on their own.

    A branch spelling readiness as preflight-only would pass this ledger, and
    the operator would file against catalogues that disagree. The row cites an
    invoice that is not stored, so it is found among the period's rows.
    """
    check = _check(_Ledger(_transaction(provider_id="a", booked=date(2024, 4, 10)), _one_sided_link_row()), operation)

    assert check.issues == ()
    assert [(link.invoice_id, link.direction.value) for link in check.link_inconsistencies] == [
        ("inv-1", "transaction-only")
    ]
    assert check.ready is False


def test_a_link_outside_the_checked_period_is_found_through_its_invoice(operation: PinnedAuthorityOperation) -> None:
    """A movement of another year citing a stored invoice that does not list it is read by key, not by period."""
    invoices = _invoice_citing_a_missing_row()
    invoice_id = next(iter(invoices.invoices))
    latest = _horizon(operation)
    citing = _transaction(provider_id="z", booked=date(latest - 2, 4, 10)).model_copy(update={"invoice_id": invoice_id})
    ledger = _Ledger(_transaction(provider_id="a", booked=date(latest, 4, 10)), citing)
    period = Period.from_year_and_code(latest, "0A")

    check = _check(ledger, operation, invoices=invoices, period=period)

    assert sorted((link.transaction_id, link.direction.value) for link in check.link_inconsistencies) == sorted(
        [("a" * 64, "invoice-only"), (citing.transaction_id, "transaction-only")]
    )
    assert ledger.windows == [(period.start_date, period.end_date)]


def test_an_empty_ledger_is_ready_only_when_its_links_are_clean(operation: PinnedAuthorityOperation) -> None:
    """The empty branch used the same conjunction, not a shortcut."""
    clean = _check(_Ledger(), operation)
    dirty = _check(_Ledger(), operation, invoices=_invoice_citing_a_missing_row())

    assert clean.ready is True
    assert clean.periods == ()
    assert clean.checked_transaction_count == 0
    assert dirty.ready is False
    assert [(link.transaction_id, link.direction.value) for link in dirty.link_inconsistencies] == [
        ("a" * 64, "invoice-only")
    ]


def test_an_explicit_period_reports_and_reads_only_that_period(operation: PinnedAuthorityOperation) -> None:
    """A named period narrows the report and the read rather than sweeping everything."""
    ledger = _Ledger(
        _transaction(provider_id="a", booked=date(2024, 4, 10)),
        _transaction(provider_id="b", booked=date(2023, 4, 10)),
    )

    period = Period.from_year_and_code(2024, "0A")
    check = _check(ledger, operation, period=period)

    assert len(check.periods) == 1
    assert "2024" in check.periods[0]
    assert check.checked_transaction_count == 1
    assert ledger.windows == [(period.start_date, period.end_date)]


def test_every_period_reaches_a_year_below_the_supported_floor(operation: PinnedAuthorityOperation) -> None:
    """A year older than the envelope is projected and checked, never refused for its year."""
    below = operation.supported_filing_years().floor - 1
    ledger = _Ledger(_transaction(provider_id="a", booked=date(below, 6, 1)))

    check = _check(ledger, operation)

    assert check.periods == (str(below),)
    assert check.checked_transaction_count == 1
