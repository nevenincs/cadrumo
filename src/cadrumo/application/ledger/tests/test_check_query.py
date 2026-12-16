"""The readiness conjunction, and the periods a sweep actually covers.

Readiness draws on two independent sources, and the case that matters is the
one where they disagree: a ledger with no preflight issue but a one-sided
invoice link is NOT ready, because the two catalogues disagree about a fact a
filing would rest on. That conjunction was stated three times in the CLI verb
with three different spellings, so nothing held the branches together.

The year derivation is the other decision covered here. A sweep over years the
ledger does not span would report on nothing; a sweep that misses a year would
declare a ledger ready without looking at part of it.
"""

from __future__ import annotations

from collections.abc import Generator, Iterable
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import override

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..check_query import ledger_check_years, read_ledger_check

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

    def load(self) -> InvoiceCatalogue:
        return self._catalogue


class _UnreadTransactionReader(InMemoryLedgerReads):
    """A transaction reader the check must not use: it checks the catalogue it was handed.

    Preflight and links describe one ledger. Reading the catalogue a second
    time for the links would cost a second whole decrypt and could describe a
    different instant from the rows the preflight inspected.
    """

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        raise AssertionError("the ledger check must check the catalogue it was given, not read it again")

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.load(operation=operation).values()
                if transaction.transaction_id in named
            ),
            authority=operation,
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        raise AssertionError(f"the ledger check must not read a partition ({start}..{end})")


def _read_ports(*, invoices: InvoiceCatalogue | None = None) -> InvoiceCatalogueReadPorts:
    return InvoiceCatalogueReadPorts(
        invoice_reader=_InvoiceReader(invoices if invoices is not None else InvoiceCatalogue()),
        transaction_reader=_UnreadTransactionReader(),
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


@contextmanager
def _stored(*transactions: Transaction, authority: GovernedFactSource) -> Generator[TransactionCatalogue]:
    """Build the deterministic catalogue consumed by the application query."""
    yield TransactionCatalogue.from_transactions(transactions, authority=authority)


def test_the_years_swept_come_from_the_rows_not_the_calendar(operation: PinnedAuthorityOperation) -> None:
    """A sweep must cover exactly the years the ledger spans."""
    catalogue = TransactionCatalogue.from_transactions(
        (
            _transaction(provider_id="a", booked=date(2023, 6, 1)),
            _transaction(provider_id="b", booked=date(2025, 2, 3)),
            _transaction(provider_id="c", booked=date(2023, 9, 9)),
        ),
        authority=operation,
    )

    assert ledger_check_years(catalogue) == (2023, 2025)


def test_an_empty_ledger_spans_no_years() -> None:
    """Nothing to check is a real state, distinct from a year with no issues."""
    assert ledger_check_years(TransactionCatalogue()) == ()


def test_a_clean_ledger_with_no_link_problems_is_ready(operation: PinnedAuthorityOperation) -> None:
    """The baseline both other cases are measured against."""
    with _stored(_transaction(provider_id="a", booked=date(2024, 4, 10)), authority=operation) as catalogue:
        check = read_ledger_check(
            bucket_id=_BUCKET, transactions=catalogue, ports=_read_ports(), profile_record=None, operation=operation
        )

    assert check.ready is True
    assert check.link_inconsistencies == ()
    assert check.periods == ("2024",)


def test_a_one_sided_invoice_link_alone_makes_a_ledger_not_ready(operation: PinnedAuthorityOperation) -> None:
    """The conjunction's load-bearing half: links can block on their own.

    A branch spelling readiness as preflight-only would pass this ledger, and
    the operator would file against catalogues that disagree.
    """
    with _stored(
        _transaction(provider_id="a", booked=date(2024, 4, 10)), _one_sided_link_row(), authority=operation
    ) as catalogue:
        check = read_ledger_check(
            bucket_id=_BUCKET,
            transactions=catalogue,
            ports=_read_ports(),
            profile_record=None,
            operation=operation,
        )

    assert check.issues == ()
    assert [(link.invoice_id, link.direction.value) for link in check.link_inconsistencies] == [
        ("inv-1", "transaction-only")
    ]
    assert check.ready is False


def test_an_empty_ledger_is_ready_only_when_its_links_are_clean(operation: PinnedAuthorityOperation) -> None:
    """The empty branch used the same conjunction, not a shortcut."""
    empty = TransactionCatalogue()

    clean = read_ledger_check(
        bucket_id=_BUCKET, transactions=empty, ports=_read_ports(), profile_record=None, operation=operation
    )
    dirty = read_ledger_check(
        bucket_id=_BUCKET,
        transactions=empty,
        ports=_read_ports(invoices=_invoice_citing_a_missing_row()),
        profile_record=None,
        operation=operation,
    )

    assert clean.ready is True
    assert clean.periods == ()
    assert clean.checked_transaction_count == 0
    assert dirty.ready is False
    assert [(link.transaction_id, link.direction.value) for link in dirty.link_inconsistencies] == [
        ("a" * 64, "invoice-only")
    ]


def test_an_explicit_period_reports_only_that_period(operation: PinnedAuthorityOperation) -> None:
    """A named period narrows the report rather than sweeping everything."""
    from ....core.period import Period

    with _stored(
        _transaction(provider_id="a", booked=date(2024, 4, 10)),
        _transaction(provider_id="b", booked=date(2023, 4, 10)),
        authority=operation,
    ) as catalogue:
        check = read_ledger_check(
            bucket_id=_BUCKET,
            transactions=catalogue,
            period=Period.from_year_and_code(2024, "0A"),
            ports=_read_ports(),
            profile_record=None,
            operation=operation,
        )

    assert len(check.periods) == 1
    assert "2024" in check.periods[0]
