"""Selection semantics for one Ledger transaction listing.

These assertions were unreachable while the logic lived in the CLI adapter: the
only coverage ran through a rendered projection over real encrypted storage, so
the ordering and paging rules could only be observed indirectly and at the cost
of a key derivation. Reading them here, against an injected catalogue, is what
makes the contract cheap enough to assert exhaustively -- and what lets a second
frontend rely on it rather than reimplementing it.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TypedDict, Unpack, cast, override

import pytest
from pydantic import ValidationError

from ....core.ledger_sort import LedgerSortField, LedgerSortOrder
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.iva.schema import IvaCashAccountingPaymentEvidence, IvaCashAccountingTreatment, IvaCategory
from ....domain.transactions.date_partition import (
    LedgerDatePartition,
)
from ....domain.transactions.dates import transaction_eligible_date_span
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.usage_ratios.model import UsageRatioProfile
from ...operations.page_contract import PageCursorRefusedError, PageSortKey
from ...review.filter import LedgerReviewFilterSpec
from ...tests.ledger_partition_support import CatalogueTransactionRepository
from ..action_ports import LedgerActionPorts
from ..list_operation import ledger_list_rows
from ..list_query import LedgerTransactionListQuery, query_ledger_transaction_list
from ..manual_read import LedgerSelectionNeedsPeriodError
from ..transaction_projection import LedgerTransactionReviewProjection

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "11111111-1111-4111-8111-111111111111"


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _transaction(
    *,
    provider_id: str,
    amount: Decimal,
    group_label: str | None = None,
    own_account_id: str | None = None,
    filing_date: date = date(_HORIZON - 2, 4, 10),
) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=filing_date,
        value_date=filing_date,
        amount=amount,
        currency="EUR",
        counterparty="Supplier SL",
        description=f"row {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(_HORIZON - 2, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="test",
        ),
        raw_fields={},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.NOT_YET_PROCESSED,
            "source_jurisdiction": "ES",
            "group_label": group_label,
            "own_account_id": own_account_id,
            "created_at": datetime(_HORIZON - 2, 4, 14, 9, 30, tzinfo=UTC),
            "modified_at": datetime(_HORIZON - 2, 4, 14, 9, 30, tzinfo=UTC),
        }
    )


class _QueryOverrides(TypedDict, total=False):
    """The fields a test may vary on a list query.

    Typed rather than ``object`` because the per-field types have to survive
    ``**`` unpacking into the model: a bare ``object`` widens every value and
    the model's own bool, int, and enum fields can no longer be checked.
    """

    group: str | None
    by_group: bool
    limit: int
    after: PageSortKey | None
    sort_by: LedgerSortField | None
    sort_order: LedgerSortOrder
    exclude_llm_rejected: bool


def _query(**overrides: Unpack[_QueryOverrides]) -> LedgerTransactionListQuery:
    return LedgerTransactionListQuery(spec=LedgerReviewFilterSpec(clauses=()), **overrides)


@contextmanager
def _stored(
    *transactions: Transaction, authority: GovernedFactSource
) -> Generator[TransactionCatalogueRepositoryProtocol]:
    """Build a deterministic transaction catalogue through the read protocol."""
    yield CatalogueTransactionRepository(
        bucket_id=_BUCKET,
        catalogue=TransactionCatalogue.from_transactions(transactions, authority=authority),
    )


class _MissingEventHistoryRepository:
    """Preserve the refusal contract when rejection filtering lacks events."""

    @staticmethod
    def load() -> object:
        raise ValueError("event history repository is required")


def _page(repository: TransactionCatalogueRepositoryProtocol, query: LedgerTransactionListQuery):
    with bundled_indexed_authority().operation() as operation:
        ports = LedgerActionPorts(
            operation=operation,
            transaction_repository=cast(Any, repository),
            bucket_event_repository=cast(Any, _MissingEventHistoryRepository()),
            invoice_repository=cast(Any, None),
            attachment_store=cast(Any, None),
            usage_ratio_profile=UsageRatioProfile(),
            usage_ratio_profile_loader=cast(Any, None),
            work_unit_repository=cast(Any, None),
            calculation_repository=cast(Any, None),
            purchase_invoice_evidence_records=(),
        )
        return query_ledger_transaction_list(query, bucket_id=_BUCKET, ports=ports, operation=operation)


def test_an_unfiltered_listing_of_fewer_rows_than_a_page_returns_every_row_and_names_no_page_after(
    operation: PinnedAuthorityOperation,
) -> None:
    """The baseline every other case is measured against."""
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00")),
        _transaction(provider_id="b", amount=Decimal("20.00")),
        authority=operation,
    ) as repository:
        page = _page(repository, _period_query("0A", _HORIZON - 2))

    assert page.total == 2
    assert len(page.results) == 2
    assert page.next_after is None
    assert page.bucket_id == _BUCKET


def test_total_counts_the_filtered_set_not_the_returned_window(operation: PinnedAuthorityOperation) -> None:
    """A window that hides rows must still say how many there were.

    Reporting the window length as the total is the failure this guards: an
    operator paging through work would be told the queue is as short as the
    page they can see.
    """
    with _stored(
        *(_transaction(provider_id=str(index), amount=Decimal("10.00")) for index in range(5)), authority=operation
    ) as repository:
        page = _page(repository, _period_query("0A", _HORIZON - 2, limit=2))

    assert page.total == 5
    assert len(page.results) == 2
    assert page.next_after is not None


@pytest.mark.parametrize(
    "order",
    [
        _QueryOverrides(),
        _QueryOverrides(sort_by=LedgerSortField.DATE, sort_order=LedgerSortOrder.DESC),
        _QueryOverrides(sort_by=LedgerSortField.AMOUNT),
        _QueryOverrides(sort_by=LedgerSortField.AMOUNT, sort_order=LedgerSortOrder.DESC),
        _QueryOverrides(by_group=True),
        _QueryOverrides(by_group=True, sort_by=LedgerSortField.AMOUNT),
    ],
)
def test_following_each_page_position_serves_every_row_once_in_the_listing_order(
    order: _QueryOverrides, operation: PinnedAuthorityOperation
) -> None:
    """Pages of two cover the seven rows exactly as one page of them all does, whatever the order."""
    rows = tuple(
        _transaction(
            provider_id=str(index),
            amount=Decimal(10 * (index % 3) + 10),
            group_label=("alpha", None, "beta")[index % 3],
            filing_date=date(_anchor_year(), 4, 10 + index % 2),
        )
        for index in range(7)
    )
    with _stored(*rows, authority=operation) as repository:
        whole = [
            item.transaction.transaction_id
            for item in _page(repository, _period_query("0A", _anchor_year(), **order)).results
        ]
        served: list[str] = []
        page = _page(repository, _period_query("0A", _anchor_year(), **(order | _QueryOverrides(limit=2))))
        served.extend(item.transaction.transaction_id for item in page.results)
        while page.next_after is not None:
            page = _page(
                repository,
                _period_query("0A", _anchor_year(), **(order | _QueryOverrides(limit=2, after=page.next_after))),
            )
            assert page.total == 7
            served.extend(item.transaction.transaction_id for item in page.results)

    assert len(whole) == 7
    assert served == whole


def test_a_date_ordered_page_continues_past_a_row_removed_since_the_page_before(
    operation: PinnedAuthorityOperation,
) -> None:
    """The position is a date and an id, not a row that must still exist."""
    rows = [
        _transaction(provider_id=str(index), amount=Decimal("10.00"), filing_date=date(_anchor_year(), 4, 10 + index))
        for index in range(4)
    ]
    with _stored(*rows, authority=operation) as repository:
        first = _page(repository, _period_query("0A", _anchor_year(), limit=2))
    assert first.next_after is not None
    with _stored(rows[0], *rows[2:], authority=operation) as repository:
        second = _page(repository, _period_query("0A", _anchor_year(), limit=2, after=first.next_after))

    assert [item.transaction.transaction_id for item in second.results] == [row.transaction_id for row in rows[2:]]
    assert second.next_after is None


@pytest.mark.parametrize(
    ("order", "after"),
    [
        (_QueryOverrides(), lambda: ("not-a-date", "a")),
        (_QueryOverrides(), lambda: ("a",)),
        (_QueryOverrides(), lambda: (1, 2)),
        (_QueryOverrides(sort_by=LedgerSortField.AMOUNT), lambda: (f"{_anchor_year()}-04-10", "a")),
        (_QueryOverrides(sort_by=LedgerSortField.AMOUNT), lambda: ("a-row-this-listing-does-not-hold",)),
    ],
)
def test_a_position_that_does_not_fit_the_listing_is_refused(
    order: _QueryOverrides, after: Callable[[], PageSortKey], operation: PinnedAuthorityOperation
) -> None:
    with (
        _stored(_transaction(provider_id="a", amount=Decimal("10.00")), authority=operation) as repository,
        pytest.raises(PageCursorRefusedError),
    ):
        _page(repository, _period_query("0A", _HORIZON - 2, **(order | _QueryOverrides(after=after()))))


def test_a_group_selection_keeps_only_that_group(operation: PinnedAuthorityOperation) -> None:
    """Group is a filter over stored labels, applied before paging."""
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00"), group_label="travel"),
        _transaction(provider_id="b", amount=Decimal("20.00"), group_label="office"),
        authority=operation,
    ) as repository:
        page = _page(repository, _period_query("0A", _HORIZON - 2, group="travel"))

    assert page.total == 1
    assert page.results[0].transaction.group_label == "travel"


def test_an_account_filter_keeps_only_rows_bound_to_that_own_account(operation: PinnedAuthorityOperation) -> None:
    """``account=`` selects one own account; unbound rows and other accounts drop out."""
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00"), own_account_id="acc-01"),
        _transaction(provider_id="b", amount=Decimal("20.00"), own_account_id="acc-02"),
        _transaction(provider_id="c", amount=Decimal("30.00")),
        authority=operation,
    ) as repository:
        page = _page(
            repository,
            LedgerTransactionListQuery(
                spec=LedgerReviewFilterSpec.from_strings(["account=acc-01", "period=0A", f"year={_HORIZON - 2}"])
            ),
        )

    assert [item.transaction.raw.provider_transaction_id for item in page.results] == ["a"]
    assert page.total == 1


def test_descending_amount_reverses_the_ascending_order(operation: PinnedAuthorityOperation) -> None:
    """Sort direction is honoured on the axis, not just the tie-break."""
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00")),
        _transaction(provider_id="b", amount=Decimal("30.00")),
        _transaction(provider_id="c", amount=Decimal("20.00")),
        authority=operation,
    ) as repository:
        ascending = _page(repository, _period_query("0A", _HORIZON - 2, sort_by=LedgerSortField.AMOUNT))
        descending = _page(
            repository,
            _period_query("0A", _HORIZON - 2, sort_by=LedgerSortField.AMOUNT, sort_order=LedgerSortOrder.DESC),
        )

    amounts = [result.transaction.raw.amount for result in ascending.results]
    assert amounts == sorted(amounts)
    assert [result.transaction.raw.amount for result in descending.results] == list(reversed(amounts))


def test_sorting_happens_before_paging(operation: PinnedAuthorityOperation) -> None:
    """A page must be the top of the sorted set, not the top of the stored one.

    Paging first and sorting the page would still return sorted rows, so the
    defect is invisible unless the first page is checked against the global
    ordering.
    """
    with _stored(
        _transaction(provider_id="a", amount=Decimal("30.00")),
        _transaction(provider_id="b", amount=Decimal("10.00")),
        _transaction(provider_id="c", amount=Decimal("20.00")),
        authority=operation,
    ) as repository:
        page = _page(repository, _period_query("0A", _HORIZON - 2, sort_by=LedgerSortField.AMOUNT, limit=1))

    assert [result.transaction.raw.amount for result in page.results] == [Decimal("10.00")]


def test_ungrouped_rows_trail_named_groups_when_partitioning(operation: PinnedAuthorityOperation) -> None:
    """Rows with no group are last, so a named block is never split by them."""
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00")),
        _transaction(provider_id="b", amount=Decimal("20.00"), group_label="office"),
        authority=operation,
    ) as repository:
        page = _page(repository, _period_query("0A", _HORIZON - 2, by_group=True))

    assert [result.transaction.group_label for result in page.results] == ["office", None]


def test_excluding_model_rejected_rows_without_an_event_repository_refuses(operation: PinnedAuthorityOperation) -> None:
    """A missing dependency must refuse, never silently return unfiltered rows."""
    with (
        _stored(_transaction(provider_id="a", amount=Decimal("10.00")), authority=operation) as repository,
        pytest.raises(ValueError, match="event history"),
    ):
        _page(repository, _period_query("0A", _HORIZON - 2, exclude_llm_rejected=True))


def test_the_sort_is_stable_and_tie_broken_by_transaction_id(operation: PinnedAuthorityOperation) -> None:
    """Equal keys must order deterministically, or paging drifts between calls."""
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00")),
        _transaction(provider_id="b", amount=Decimal("10.00")),
        authority=operation,
    ) as repository:
        page = _page(repository, _period_query("0A", _HORIZON - 2, sort_by=LedgerSortField.AMOUNT))

    ordered = [result.transaction.transaction_id for result in page.results]
    assert ordered == sorted(ordered)


def _cash_accounting_transaction(*, provider_id: str, filing_date: date, operation_date: date) -> Transaction:
    """A criterio-de-caja row whose devengo date sits apart from its ledger filing date."""
    base = _transaction(provider_id=provider_id, amount=Decimal("1210.00"), filing_date=filing_date)
    return Transaction.model_validate(
        {
            **base.model_dump(),
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("domestic_general"),
            "cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"),
            "operation_date": operation_date,
            "cash_accounting_payment_evidence": (
                IvaCashAccountingPaymentEvidence(
                    payment_date=filing_date,
                    taxable_base=Decimal("1000.00"),
                    iva_amount=Decimal("210.00"),
                    recargo_amount=Decimal("0.00"),
                ),
            ),
            "classified_at": datetime(_HORIZON - 2, 4, 14, 9, 30, tzinfo=UTC),
            "classified_by": "manual",
        }
    )


class _PartitionOnlyRepository(CatalogueTransactionRepository):
    """A read port that serves a period read from its date partition alone.

    The in-window half is chosen by overlap with each row's eligible date span,
    the same candidate superset the stored partition returns, so it can hold a
    row whose filing date lies outside the window. A whole-catalogue read
    refuses, which is what makes reaching for it observable.
    """

    def __init__(self, *, bucket_id: str, catalogue: TransactionCatalogue) -> None:
        super().__init__(bucket_id=bucket_id, catalogue=catalogue)
        self.windows: list[tuple[date, date]] = []

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        raise AssertionError("a period listing read the whole catalogue")

    @override
    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        self.windows.append((start, end))
        in_window: list[Transaction] = []
        for transaction in self._catalogue.values():
            earliest, latest = transaction_eligible_date_span(transaction, authority=operation)
            if earliest <= end and latest >= start:
                in_window.append(transaction)
        return LedgerDatePartition(
            in_window=TransactionCatalogue.from_transactions(in_window, authority=operation), index_complete=True
        )


def _period_query(period: str, year: int, **overrides: Unpack[_QueryOverrides]) -> LedgerTransactionListQuery:
    return LedgerTransactionListQuery(
        spec=LedgerReviewFilterSpec.from_strings([f"period={period}", f"year={year}"]), **overrides
    )


def test_a_period_listing_reads_only_that_periods_date_partition(operation: PinnedAuthorityOperation) -> None:
    """A period filter asks for its own window and never decrypts the whole bucket."""
    repository = _PartitionOnlyRepository(
        bucket_id=_BUCKET,
        catalogue=TransactionCatalogue.from_transactions(
            (
                _transaction(provider_id="before", amount=Decimal("1.00"), filing_date=date(_HORIZON - 2, 3, 31)),
                _transaction(provider_id="first", amount=Decimal("2.00"), filing_date=date(_HORIZON - 2, 4, 1)),
                _transaction(provider_id="last", amount=Decimal("3.00"), filing_date=date(_HORIZON - 2, 6, 30)),
                _transaction(provider_id="after", amount=Decimal("4.00"), filing_date=date(_HORIZON - 2, 7, 1)),
            ),
            authority=operation,
        ),
    )

    page = _page(repository, _period_query("2T", _HORIZON - 2, sort_by=LedgerSortField.DATE))

    assert repository.windows == [(date(_HORIZON - 2, 4, 1), date(_HORIZON - 2, 6, 30))]
    assert [item.transaction.raw.provider_transaction_id for item in page.results] == ["first", "last"]
    assert page.total == 2
    assert page.next_after is None


def test_a_period_listing_narrows_the_partition_superset_to_the_filing_date(
    operation: PinnedAuthorityOperation,
) -> None:
    """A row the partition offers only for its devengo date stays off the period page.

    The partition selects candidates by eligible date span, so a criterio-de-caja
    row filed in July but accrued in May is in its in-window half. The listing
    filters on the ledger filing date; showing that row would make the period
    page disagree with the full-scan page.
    """
    accrued_in_window = _cash_accounting_transaction(
        provider_id="accrued-in-window", filing_date=date(_HORIZON - 2, 7, 15), operation_date=date(_HORIZON - 2, 5, 2)
    )
    filed_in_window = _cash_accounting_transaction(
        provider_id="filed-in-window", filing_date=date(_HORIZON - 2, 5, 20), operation_date=date(_HORIZON - 2, 3, 2)
    )
    repository = _PartitionOnlyRepository(
        bucket_id=_BUCKET,
        catalogue=TransactionCatalogue.from_transactions(
            (
                accrued_in_window,
                filed_in_window,
                _transaction(provider_id="plain", amount=Decimal("5.00"), filing_date=date(_HORIZON - 2, 6, 1)),
            ),
            authority=operation,
        ),
    )
    offered = repository.partition_by_date_range(
        date(_HORIZON - 2, 4, 1), date(_HORIZON - 2, 6, 30), operation=operation
    ).in_window
    assert accrued_in_window.transaction_id in offered.transactions, (
        "fixture must place the devengo-only row inside the partition superset for this proof to mean anything"
    )

    page = _page(repository, _period_query("2T", _HORIZON - 2, sort_by=LedgerSortField.DATE))

    assert [item.transaction.raw.provider_transaction_id for item in page.results] == ["filed-in-window", "plain"]
    assert page.total == 2


def test_a_text_selection_without_a_period_is_refused(operation: PinnedAuthorityOperation) -> None:
    """A selection the indexes cannot place needs a period's rows to search, never the whole ledger."""
    with (
        _stored(
            _transaction(provider_id="a", amount=Decimal("10.00")),
            _transaction(provider_id="b", amount=Decimal("20.00")),
            authority=operation,
        ) as repository,
        pytest.raises(LedgerSelectionNeedsPeriodError),
    ):
        _page(repository, LedgerTransactionListQuery(spec=LedgerReviewFilterSpec.from_strings(["text=row a"])))


def test_a_text_selection_with_the_year_of_its_rows_returns_the_matching_row(
    operation: PinnedAuthorityOperation,
) -> None:
    with _stored(
        _transaction(provider_id="a", amount=Decimal("10.00")),
        _transaction(provider_id="b", amount=Decimal("20.00")),
        authority=operation,
    ) as repository:
        page = _page(
            repository,
            LedgerTransactionListQuery(
                spec=LedgerReviewFilterSpec.from_strings(["text=row a", "period=0A", f"year={_HORIZON - 2}"])
            ),
        )

    assert [item.transaction.raw.provider_transaction_id for item in page.results] == ["a"]
    assert page.total == 1


def test_a_listed_row_names_the_own_account_it_is_bound_to_and_never_its_number(
    operation: PinnedAuthorityOperation,
) -> None:
    bound = ledger_list_rows(
        (_transaction(provider_id="a", amount=Decimal("10.00"), own_account_id="acc-01"),), operation=operation
    )[0]
    unbound = ledger_list_rows((_transaction(provider_id="b", amount=Decimal("20.00")),), operation=operation)[0]

    assert bound.own_account_id == "acc-01"
    assert unbound.own_account_id is None
    assert "acc-01" not in bound.transaction.model_dump_json()
    with pytest.raises(ValidationError):
        LedgerTransactionReviewProjection(
            transaction=bound.transaction,
            review_status=bound.review_status,
            takes_expense_category=bound.takes_expense_category,
            group_label=None,
            own_account_id="ES9121000418450200051332",
            classification_reason_source=bound.classification_reason_source,
            classification_reason_words=bound.classification_reason_words,
            classification_reason_words_language=bound.classification_reason_words_language,
        )
