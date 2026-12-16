"""A period-filtered Ledger listing over real encrypted storage, index written or rebuilt.

A period page reads only the date partition of the bucket, through the ledger
index written with every row. These tests seed a real bucket through the
production read composition, then compare the page served from the index
written with the rows with the page served after the store lost its index,
where the repository must rebuild it from the stored rows rather than serve
an empty ledger.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import String, delete, select, type_coerce
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.profile.store_upgrade import ProfileStoreNeedsUpgradeError
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.sql.session import session_scope
from ...adapters.persistence.storage.sql.tables import (
    ledger_transaction_day_count_table,
    ledger_transaction_index_table,
)
from ...adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ...application.ledger.list_query import (
    LedgerTransactionListPageV1,
    LedgerTransactionListQuery,
    query_ledger_transaction_list,
)
from ...application.review.filter import LedgerReviewFilterSpec
from ...core.ledger_sort import LedgerSortField, LedgerSortOrder
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.iva.schema import IvaCashAccountingPaymentEvidence, IvaCashAccountingTreatment, IvaCategory
from ...domain.transactions.enums import BusinessClassification, TransactionDirection
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..ledger_action_composition import compose_ledger_read_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "55555555-5555-4555-8555-555555555555"


@dataclass(frozen=True)
class _Row:
    """One synthetic ledger row and the facts the listing filters and orders on."""

    provider_id: str
    booked: date
    value: date | None = None
    amount: Decimal = Decimal("10.00")
    group_label: str | None = None
    classification: BusinessClassification = BusinessClassification.BUSINESS
    accrued: date | None = None


#: Boundary rows around the fourth quarter of 2030. The listing keys on the
#: value date when present, else the booked date; the accrued rows are
#: criterio-de-caja rows whose devengo date sits apart from that filing date.
_ROWS: tuple[_Row, ...] = (
    _Row("q3-last-day", booked=date(2030, 9, 30)),
    _Row("q4-first-day", booked=date(2030, 10, 1), amount=Decimal("40.00"), group_label="office"),
    _Row("booked-q3-valued-q4", booked=date(2030, 9, 30), value=date(2030, 10, 1), amount=Decimal("5.00")),
    _Row(
        "q4-mid-travel",
        booked=date(2030, 11, 15),
        amount=Decimal("30.00"),
        group_label="travel",
        classification=BusinessClassification.NOT_YET_PROCESSED,
    ),
    _Row("q4-mid-office", booked=date(2030, 11, 15), amount=Decimal("20.00"), group_label="office"),
    _Row(
        "q4-last-day",
        booked=date(2030, 12, 31),
        amount=Decimal("15.00"),
        classification=BusinessClassification.NOT_YET_PROCESSED,
    ),
    _Row("booked-q4-valued-next-year", booked=date(2030, 12, 31), value=date(2031, 1, 1)),
    _Row("next-year-first-day", booked=date(2031, 1, 1)),
    _Row("same-quarter-prior-year", booked=date(2029, 11, 15)),
    _Row("filed-next-year-accrued-q4", booked=date(2031, 1, 15), amount=Decimal("1210.00"), accrued=date(2030, 11, 2)),
    _Row("filed-q4-accrued-q3", booked=date(2030, 12, 1), amount=Decimal("1210.00"), accrued=date(2030, 8, 3)),
)

#: Independently stated: the rows whose filing date falls in 2030-Q4.
_Q4_2030: frozenset[str] = frozenset(
    {
        "q4-first-day",
        "booked-q3-valued-q4",
        "q4-mid-travel",
        "q4-mid-office",
        "q4-last-day",
        "filed-q4-accrued-q3",
    }
)
_Q1_2031: frozenset[str] = frozenset(
    {"booked-q4-valued-next-year", "next-year-first-day", "filed-next-year-accrued-q4"}
)


def _transaction(row: _Row) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=row.provider_id,
        booked_date=row.booked,
        value_date=row.value,
        amount=row.amount,
        currency="EUR",
        counterparty="Proveedor Sintetico SL",
        description=f"row {row.provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="d" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(2031, 2, 1, 9, 0, tzinfo=UTC),
            provider_name="synthetic provider",
        ),
        raw_fields={"Concepto": row.provider_id},
    )
    fields: dict[str, object] = {
        "raw": raw,
        "direction": TransactionDirection.OUTGOING,
        "business_classification": row.classification,
        "source_jurisdiction": "ES",
        "group_label": row.group_label,
        "created_at": datetime(2031, 2, 1, 9, 0, tzinfo=UTC),
        "modified_at": datetime(2031, 2, 1, 9, 0, tzinfo=UTC),
    }
    if row.accrued is not None:
        fields |= {
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("domestic_general"),
            "cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"),
            "operation_date": row.accrued,
            "cash_accounting_payment_evidence": (
                IvaCashAccountingPaymentEvidence(
                    payment_date=row.value or row.booked,
                    taxable_base=Decimal("1000.00"),
                    iva_amount=Decimal("210.00"),
                    recargo_amount=Decimal("0.00"),
                ),
            ),
            "classified_at": datetime(2031, 2, 1, 10, 0, tzinfo=UTC),
            "classified_by": "manual",
        }
    return Transaction.model_validate(fields)


def _query(filters: tuple[str, ...], **options: object) -> LedgerTransactionListQuery:
    return LedgerTransactionListQuery.model_validate(
        {"spec": LedgerReviewFilterSpec.from_strings(filters), **options},
    )


_Q4 = ("period=4T", "year=2030")

_Q4_BY_DATE = _query(_Q4, sort_by=LedgerSortField.DATE)
_Q4_FIRST_PAGE = _query(_Q4, sort_by=LedgerSortField.DATE, limit=2)
_Q4_OFFICE = _query(_Q4, group="office", sort_by=LedgerSortField.DATE)
_Q4_PENDING = _query((*_Q4, "status=pending"))
_Q1_2031_BY_DATE = _query(("period=1T", "year=2031"), sort_by=LedgerSortField.DATE)
_EMPTY_PERIOD = _query(("period=2T", "year=2030"))

#: The listing shapes whose pages must not depend on which read path served them.
_QUERIES: tuple[LedgerTransactionListQuery, ...] = (
    _query(_Q4),
    _Q4_BY_DATE,
    _Q4_FIRST_PAGE,
    _query(_Q4, sort_by=LedgerSortField.AMOUNT, sort_order=LedgerSortOrder.DESC),
    _query(_Q4, by_group=True),
    _Q4_OFFICE,
    _Q4_PENDING,
    _query(("period=12", "year=2030"), sort_by=LedgerSortField.DATE),
    _query(("period=01", "year=2031"), sort_by=LedgerSortField.DATE),
    _Q1_2031_BY_DATE,
    _EMPTY_PERIOD,
    _query(("period=0A", "year=2030"), sort_by=LedgerSortField.DATE, limit=3),
)


@pytest.fixture
def transactions(authority_operation: PinnedAuthorityOperation) -> dict[str, Transaction]:
    """Build the boundary rows under the pinned authority their IVA vocabulary needs."""
    del authority_operation
    return {row.provider_id: _transaction(row) for row in _ROWS}


@pytest.fixture
def seeded_profile(tmp_path: Path, transactions: dict[str, Transaction]) -> Iterator[TestRuntimeProfile]:
    """Yield a real bucket holding the boundary rows with a complete date index."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        stored = TransactionCatalogueRepository(bucket_id=_BUCKET)
        stored.save(
            TransactionCatalogue.from_transactions(transactions.values(), authority=pinned_operation_for_tests()),
            operation=pinned_operation_for_tests(),
        )
        # The profile worker adopts the stored layout at admission, before any read.
        stored.adopt_stored_layout(operation=pinned_operation_for_tests())
        yield profile


def _pages(operation: PinnedAuthorityOperation) -> tuple[LedgerTransactionListPageV1, ...]:
    ports = compose_ledger_read_ports(bucket_id=_BUCKET, operation=operation)
    return tuple(
        query_ledger_transaction_list(query, bucket_id=_BUCKET, ports=ports, operation=operation) for query in _QUERIES
    )


def _pages_from(
    operation: PinnedAuthorityOperation, first: LedgerTransactionListQuery
) -> tuple[LedgerTransactionListPageV1, ...]:
    """Read ``first`` and every page after it, each from the position the page before named."""
    ports = compose_ledger_read_ports(bucket_id=_BUCKET, operation=operation)
    pages = [query_ledger_transaction_list(first, bucket_id=_BUCKET, ports=ports, operation=operation)]
    while pages[-1].next_after is not None:
        following = first.model_copy(update={"after": pages[-1].next_after})
        pages.append(query_ledger_transaction_list(following, bucket_id=_BUCKET, ports=ports, operation=operation))
    return tuple(pages)


def _lose_index(profile: TestRuntimeProfile) -> None:
    """Leave the encrypted rows stored with no index, as a store copied without it arrives."""
    with session_scope(profile.repository.engine) as session:
        for table in (ledger_transaction_index_table, ledger_transaction_day_count_table):
            session.execute(delete(table).where(table.c.bucket_id == _BUCKET))


def _indexed_ids(profile: TestRuntimeProfile) -> frozenset[str]:
    with session_scope(profile.repository.engine) as session:
        return frozenset(
            session.execute(
                select(type_coerce(ledger_transaction_index_table.c.transaction_id, String())).where(
                    ledger_transaction_index_table.c.bucket_id == _BUCKET,
                ),
            ).scalars()
        )


def _provider_ids(page: LedgerTransactionListPageV1) -> list[str]:
    return [item.transaction.raw.provider_transaction_id for item in page.results]


def test_a_period_page_from_the_date_index_selects_exactly_the_filing_date_window(
    seeded_profile: TestRuntimeProfile,
    authority_operation: PinnedAuthorityOperation,
    transactions: dict[str, Transaction],
) -> None:
    """Boundary dates, the value-date key and devengo-only candidates resolve as stated."""

    pages = dict(zip(_QUERIES, _pages(authority_operation), strict=True))

    q4 = pages[_Q4_BY_DATE]
    assert set(_provider_ids(q4)) == _Q4_2030
    assert q4.total == len(_Q4_2030)
    assert q4.next_after is None
    filing_dates = [item.transaction.raw.value_date or item.transaction.raw.booked_date for item in q4.results]
    assert filing_dates == sorted(filing_dates)
    assert [item.transaction for item in q4.results] == [transactions[provider_id] for provider_id in _provider_ids(q4)]

    paged = _pages_from(authority_operation, _Q4_FIRST_PAGE)
    assert paged[0] == pages[_Q4_FIRST_PAGE]
    assert [provider_id for page in paged for provider_id in _provider_ids(page)] == _provider_ids(q4)
    assert [page.total for page in paged] == [len(_Q4_2030)] * 3
    assert [len(page.results) <= 2 for page in paged] == [True] * 3

    assert set(_provider_ids(pages[_Q1_2031_BY_DATE])) == _Q1_2031
    assert _provider_ids(pages[_Q4_PENDING]) == ["q4-mid-travel", "q4-last-day"]
    assert _provider_ids(pages[_Q4_OFFICE]) == ["q4-first-day", "q4-mid-office"]

    empty = pages[_EMPTY_PERIOD]
    assert empty.results == ()
    assert empty.total == 0
    assert empty.next_after is None


def test_a_store_without_its_index_is_refused_until_adopted_and_then_serves_the_same_pages(
    seeded_profile: TestRuntimeProfile,
    authority_operation: PinnedAuthorityOperation,
    transactions: dict[str, Transaction],
) -> None:
    """A store that lost its index costs one adoption, never a row: every page matches the page before.

    A read that trusted an empty index would serve an empty ledger with
    nothing to say the rows were there, so the read is refused until the
    store is adopted.
    """
    written_pages = _pages(authority_operation)
    written_chain = _pages_from(authority_operation, _Q4_FIRST_PAGE)
    every_id = frozenset(transaction.transaction_id for transaction in transactions.values())
    assert _indexed_ids(seeded_profile) == every_id

    _lose_index(seeded_profile)
    assert _indexed_ids(seeded_profile) == frozenset(), (
        "fixture must leave the store without its index for this proof to mean anything"
    )

    with pytest.raises(ProfileStoreNeedsUpgradeError):
        _pages(authority_operation)
    # The profile worker adopts the stored layout at admission; a read never does.
    TransactionCatalogueRepository(bucket_id=_BUCKET).adopt_stored_layout(operation=authority_operation)

    rebuilt_pages = _pages(authority_operation)
    assert _pages_from(authority_operation, _Q4_FIRST_PAGE) == written_chain

    for query, written, rebuilt in zip(_QUERIES, written_pages, rebuilt_pages, strict=True):
        assert rebuilt == written, f"page after the rebuild differs from the page before for {query!r}"
    assert set(_provider_ids(rebuilt_pages[_QUERIES.index(_Q4_BY_DATE)])) == _Q4_2030
    assert _indexed_ids(seeded_profile) == every_id
