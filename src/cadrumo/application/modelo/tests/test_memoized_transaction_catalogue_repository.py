"""Application contract tests for the transaction-catalogue read cache.

The memoized wrapper is an application policy: it caches immutable reads for
one calculation and invalidates every read cache after a write.  These tests
exercise that contract through the domain repository protocol and an
in-memory fake.  Encrypted SQL persistence is covered by the companion profile
adapter test, so this inward suite does not need to know the storage adapter.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from datetime import date
from typing import override

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.transactions.date_partition import LedgerDatePartition, OutOfWindowTransactionIndexEntry
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import TransactionCatalogue
from ....domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...aggregation.invoice_iva_source import PeriodInvoiceIvaSide, period_invoice_iva_side
from ...aggregation.iva_transaction import classify_iva_transaction, iva_admissions_of, iva_transaction_gate_issue
from ..calculation_shared_reads import CalculationSharedReads
from ..invoice_catalogue_cache import MemoizedInvoiceCatalogueReader
from ..transaction_catalogue_cache import MemoizedTransactionCatalogueRepository
from .memoized_transaction_catalogue_support import (
    memoized_catalogue,
    memoized_transaction,
    memoized_transaction_ids,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "51515151-5151-4151-9151-515151515151"
_YEAR = filing_year_envelope().horizon


def _month_window(month: int) -> tuple[date, date]:
    """Return the first and last day of one month of the exercise, whatever its leap status."""
    return date(_YEAR, month, 1), date(_YEAR, month, calendar.monthrange(_YEAR, month)[1])


class _InMemoryTransactionCatalogueRepository(InMemoryLedgerReads, TransactionCatalogueRepositoryProtocol):
    """Small protocol fake whose catalogue can change behind the cache."""

    def __init__(self) -> None:
        self.memoized_catalogue = TransactionCatalogue()
        self.load_by_ids_calls = 0

    @property
    @override
    def bucket_id(self) -> str:
        return _BUCKET_ID

    @override
    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        return bool(self.memoized_catalogue.transactions)

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return self.memoized_catalogue

    @override
    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.memoized_catalogue.values()
                if start <= transaction.raw.booked_date <= end
            ),
            authority=operation,
        )

    @override
    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        self.load_by_ids_calls += 1
        requested = tuple(sorted(set(transaction_ids)))
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction_id in requested
                if (transaction := self.memoized_catalogue.get(transaction_id)) is not None
            ),
            authority=operation,
        )

    @override
    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        in_window = tuple(
            transaction
            for transaction in self.memoized_catalogue.values()
            if start <= transaction.raw.booked_date <= end
        )
        out_of_window = tuple(
            OutOfWindowTransactionIndexEntry(
                transaction_id=transaction.transaction_id,
                filing_date=transaction.raw.booked_date,
            )
            for transaction in self.memoized_catalogue.values()
            if not start <= transaction.raw.booked_date <= end
        )
        return LedgerDatePartition(
            in_window=TransactionCatalogue.from_transactions(in_window, authority=operation),
            out_of_window=out_of_window,
            index_complete=True,
        )

    @override
    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        self.memoized_catalogue = catalogue


@pytest.fixture
def repository() -> _InMemoryTransactionCatalogueRepository:
    return _InMemoryTransactionCatalogueRepository()


def test_date_range_cache_is_keyed_by_exact_window(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    added_january_transaction = memoized_transaction("provider-row-2", date(_YEAR, 1, 25))
    april_transaction = memoized_transaction("provider-row-3", date(_YEAR, 4, 10))
    repository.save(
        memoized_catalogue(january_transaction, april_transaction, authority=operation), operation=operation
    )
    memoized = MemoizedTransactionCatalogueRepository(repository)
    january_window = _month_window(1)

    first_january_load = memoized.load_for_date_range(*january_window, operation=operation)
    repository.save(
        memoized_catalogue(january_transaction, added_january_transaction, april_transaction, authority=operation),
        operation=operation,
    )
    repeated_january_load = memoized.load_for_date_range(*january_window, operation=operation)
    april_load = memoized.load_for_date_range(*_month_window(4), operation=operation)

    assert repeated_january_load is first_january_load
    assert memoized_transaction_ids(repeated_january_load) == {january_transaction.transaction_id}
    assert memoized_transaction_ids(april_load) == {april_transaction.transaction_id}
    assert memoized_transaction_ids(repository.load_for_date_range(*january_window, operation=operation)) == {
        january_transaction.transaction_id,
        added_january_transaction.transaction_id,
    }


def test_targeted_id_cache_is_canonical_and_independent(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    first_transaction = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    second_transaction = memoized_transaction("provider-row-2", date(_YEAR, 2, 15))
    added_transaction = memoized_transaction("provider-row-3", date(_YEAR, 3, 15))
    repository.save(memoized_catalogue(first_transaction, second_transaction, authority=operation), operation=operation)
    memoized = MemoizedTransactionCatalogueRepository(repository)

    first = memoized.load_by_ids(
        (second_transaction.transaction_id, first_transaction.transaction_id), operation=operation
    )
    repository.save(
        memoized_catalogue(first_transaction, second_transaction, added_transaction, authority=operation),
        operation=operation,
    )
    repeated = memoized.load_by_ids(
        (first_transaction.transaction_id, second_transaction.transaction_id), operation=operation
    )
    added = memoized.load_by_ids((added_transaction.transaction_id,), operation=operation)

    assert repeated is first
    assert memoized_transaction_ids(repeated) == {first_transaction.transaction_id, second_transaction.transaction_id}
    assert memoized_transaction_ids(added) == {added_transaction.transaction_id}


def test_targeted_id_read_reuses_an_already_decrypted_partition(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    february_transaction = memoized_transaction("provider-row-2", date(_YEAR, 2, 15))
    repository.save(
        memoized_catalogue(january_transaction, february_transaction, authority=operation), operation=operation
    )
    memoized = MemoizedTransactionCatalogueRepository(repository)

    partition = memoized.partition_by_date_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31), operation=operation)
    full_partition_read = memoized.load_by_ids(tuple(partition.in_window.transactions), operation=operation)
    repository.save(memoized_catalogue(february_transaction, authority=operation), operation=operation)
    targeted = memoized.load_by_ids((january_transaction.transaction_id,), operation=operation)

    assert full_partition_read is partition.in_window
    assert targeted.get(january_transaction.transaction_id) is partition.in_window.get(
        january_transaction.transaction_id,
    )
    assert memoized_transaction_ids(targeted) == {january_transaction.transaction_id}
    assert repository.load_by_ids_calls == 0
    assert (
        memoized_transaction_ids(repository.load_by_ids((january_transaction.transaction_id,), operation=operation))
        == set()
    )


def test_targeted_id_read_reuses_an_already_decrypted_dated_window(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    february_transaction = memoized_transaction("provider-row-2", date(_YEAR, 2, 15))
    april_transaction = memoized_transaction("provider-row-3", date(_YEAR, 4, 10))
    repository.save(
        memoized_catalogue(january_transaction, february_transaction, april_transaction, authority=operation),
        operation=operation,
    )
    memoized = MemoizedTransactionCatalogueRepository(repository)

    window = memoized.load_dated_in_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31), operation=operation)
    whole_window = memoized.load_by_ids(tuple(window.transactions), operation=operation)
    held = memoized.load_by_ids((january_transaction.transaction_id,), operation=operation)

    assert memoized_transaction_ids(window) == {january_transaction.transaction_id, february_transaction.transaction_id}
    assert whole_window is window
    assert held.get(january_transaction.transaction_id) is window.get(january_transaction.transaction_id)
    assert memoized_transaction_ids(held) == {january_transaction.transaction_id}
    assert repository.load_by_ids_calls == 0

    # A set the window does not hold whole is read from the repository, all of it.
    straddling = memoized.load_by_ids(
        (january_transaction.transaction_id, april_transaction.transaction_id), operation=operation
    )

    assert memoized_transaction_ids(straddling) == {
        january_transaction.transaction_id,
        april_transaction.transaction_id,
    }
    assert repository.load_by_ids_calls == 1


def test_partition_cache_is_keyed_by_exact_window(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    added_january_transaction = memoized_transaction("provider-row-2", date(_YEAR, 1, 25))
    april_transaction = memoized_transaction("provider-row-3", date(_YEAR, 4, 10))
    repository.save(
        memoized_catalogue(january_transaction, april_transaction, authority=operation), operation=operation
    )
    memoized = MemoizedTransactionCatalogueRepository(repository)
    january_window = _month_window(1)

    first_january_partition = memoized.partition_by_date_range(*january_window, operation=operation)
    repository.save(
        memoized_catalogue(january_transaction, added_january_transaction, april_transaction, authority=operation),
        operation=operation,
    )
    repeated_january_partition = memoized.partition_by_date_range(*january_window, operation=operation)
    april_partition = memoized.partition_by_date_range(*_month_window(4), operation=operation)

    assert repeated_january_partition is first_january_partition
    assert memoized_transaction_ids(repeated_january_partition.in_window) == {january_transaction.transaction_id}
    assert memoized_transaction_ids(april_partition.in_window) == {april_transaction.transaction_id}
    live_january_partition = repository.partition_by_date_range(*january_window, operation=operation)
    assert memoized_transaction_ids(live_january_partition.in_window) == {
        january_transaction.transaction_id,
        added_january_transaction.transaction_id,
    }


def test_exists_save_and_bucket_id_delegate_to_repository(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    memoized = MemoizedTransactionCatalogueRepository(repository)
    first_transaction = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    replacement_transaction = memoized_transaction("provider-row-2", date(_YEAR, 3, 15))

    assert memoized.bucket_id == _BUCKET_ID
    assert memoized.exists(operation=operation) is False

    repository.save(memoized_catalogue(first_transaction, authority=operation), operation=operation)
    assert memoized.exists(operation=operation) is True

    march_window = _month_window(3)
    assert memoized_transaction_ids(every_transaction(memoized, operation=operation)) == {
        first_transaction.transaction_id
    }
    assert memoized_transaction_ids(memoized.load_for_date_range(*march_window, operation=operation)) == set()
    assert (
        memoized_transaction_ids(memoized.partition_by_date_range(*march_window, operation=operation).in_window)
        == set()
    )
    assert memoized_transaction_ids(memoized.load_by_ids((first_transaction.transaction_id,), operation=operation)) == {
        first_transaction.transaction_id,
    }

    memoized.save(memoized_catalogue(replacement_transaction, authority=operation), operation=operation)

    expected = {replacement_transaction.transaction_id}
    assert memoized_transaction_ids(every_transaction(memoized, operation=operation)) == expected
    assert memoized_transaction_ids(memoized.load_for_date_range(*march_window, operation=operation)) == expected
    assert (
        memoized_transaction_ids(memoized.partition_by_date_range(*march_window, operation=operation).in_window)
        == expected
    )
    assert (
        memoized_transaction_ids(memoized.load_by_ids((replacement_transaction.transaction_id,), operation=operation))
        == expected
    )
    assert (
        memoized_transaction_ids(memoized.load_by_ids((first_transaction.transaction_id,), operation=operation))
        == set()
    )
    assert memoized_transaction_ids(repository.load(operation=operation)) == expected


class _CountingInvoiceReader:
    """An empty invoice catalogue that counts how often it is read."""

    def __init__(self) -> None:
        self.reads = 0

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        del operation
        self.reads += 1
        return InvoiceCatalogue()


class _Store:
    """One invocation's view of a store: its readers and an epoch the test moves with each outside write."""

    def __init__(self, repository: _InMemoryTransactionCatalogueRepository) -> None:
        self.epoch = 0
        self.invoice_reader = _CountingInvoiceReader()
        self.invoices = MemoizedInvoiceCatalogueReader(self.invoice_reader, bucket_id=_BUCKET_ID)
        self.reads = CalculationSharedReads(
            MemoizedTransactionCatalogueRepository(repository),
            invoices=self.invoices,
            store_epoch=lambda: str(self.epoch),
        )


def _quarter(code: str) -> Period:
    return Period.from_year_and_code(_YEAR, code)


def _invoice_side_ids(store: _Store, period: Period, operation: PinnedAuthorityOperation) -> tuple[object, set[str]]:
    """The period's invoice side as a phase makes it, with the ids of the movements it leaves to the ledger."""
    window = store.reads.transactions.partition_by_date_range(
        period.start_date, period.end_date, operation=operation
    ).in_window
    side = period_invoice_iva_side(
        tuple(store.invoices.load(operation=operation).values()),
        bucket_id=_BUCKET_ID,
        period=period,
        window=window,
        repository=store.reads.transactions,
        operation=operation,
    )
    return side, memoized_transaction_ids(side.unpaid_window)


def test_phases_of_one_invocation_share_their_reads_while_the_store_has_not_moved(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    repository.save(memoized_catalogue(january, authority=operation), operation=operation)
    store = _Store(repository)

    store.reads.admit()
    checked_side, checked_ids = _invoice_side_ids(store, _quarter("1T"), operation)
    store.reads.admit()
    calculated_side, calculated_ids = _invoice_side_ids(store, _quarter("1T"), operation)

    assert calculated_side is checked_side
    assert checked_ids == calculated_ids == {january.transaction_id}
    assert store.invoice_reader.reads == 1


def test_a_ledger_change_between_two_phases_is_read_by_the_second(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    added = memoized_transaction("provider-row-2", date(_YEAR, 2, 15))
    repository.save(memoized_catalogue(january, authority=operation), operation=operation)
    store = _Store(repository)

    store.reads.admit()
    checked_side, checked_ids = _invoice_side_ids(store, _quarter("1T"), operation)
    repository.save(memoized_catalogue(january, added, authority=operation), operation=operation)
    store.epoch += 1
    store.reads.admit()
    calculated_side, calculated_ids = _invoice_side_ids(store, _quarter("1T"), operation)

    assert checked_ids == {january.transaction_id}
    assert calculated_side is not checked_side
    assert calculated_ids == {january.transaction_id, added.transaction_id}
    assert store.invoice_reader.reads == 2


def test_a_second_invocation_reads_the_ledger_the_first_one_left(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    added = memoized_transaction("provider-row-2", date(_YEAR, 2, 15))
    repository.save(memoized_catalogue(january, authority=operation), operation=operation)
    first = _Store(repository)
    first.reads.admit()
    first_side, first_ids = _invoice_side_ids(first, _quarter("1T"), operation)
    repository.save(memoized_catalogue(january, added, authority=operation), operation=operation)

    second = _Store(repository)
    second.reads.admit()
    second_side, second_ids = _invoice_side_ids(second, _quarter("1T"), operation)

    assert first_ids == {january.transaction_id}
    assert second_side is not first_side
    assert second_ids == {january.transaction_id, added.transaction_id}
    assert second.invoice_reader.reads == 1


def test_two_periods_of_one_invocation_keep_their_own_reads(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    april = memoized_transaction("provider-row-2", date(_YEAR, 4, 10))
    repository.save(memoized_catalogue(january, april, authority=operation), operation=operation)
    store = _Store(repository)
    store.reads.admit()

    first_side, first_ids = _invoice_side_ids(store, _quarter("1T"), operation)
    second_side, second_ids = _invoice_side_ids(store, _quarter("2T"), operation)
    first_again, _ids = _invoice_side_ids(store, _quarter("1T"), operation)

    assert first_ids == {january.transaction_id}
    assert second_ids == {april.transaction_id}
    assert second_side is not first_side
    assert first_again is first_side


def test_a_phase_that_fails_keeps_nothing_for_the_next(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    repository.save(memoized_catalogue(january, authority=operation), operation=operation)
    memoized = MemoizedTransactionCatalogueRepository(repository)
    period = _quarter("1T")
    window = memoized.partition_by_date_range(period.start_date, period.end_date, operation=operation).in_window

    def refused() -> PeriodInvoiceIvaSide:
        raise LookupError("refused")

    with pytest.raises(LookupError):
        memoized.period_invoice_iva_side(_BUCKET_ID, period, (window, operation), refused)
    side = period_invoice_iva_side(
        (), bucket_id=_BUCKET_ID, period=period, window=window, repository=memoized, operation=operation
    )

    assert memoized_transaction_ids(side.unpaid_window) == {january.transaction_id}


def test_a_movement_is_admitted_for_iva_once_for_the_check_and_the_calculation_of_one_operation(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    repository.save(memoized_catalogue(january, authority=operation), operation=operation)
    store = _Store(repository)
    store.reads.admit()
    admissions = iva_admissions_of(store.reads.transactions)
    assert admissions is not None
    period = _quarter("1T")

    alone = classify_iva_transaction(january, resolved_period=period, operation=operation)
    checked = iva_transaction_gate_issue(january, resolved_period=period, operation=operation, admissions=admissions)
    kept = admissions.admission(january, resolved_period=period, operation=operation)
    calculated = classify_iva_transaction(january, resolved_period=period, operation=operation, admissions=admissions)

    assert admissions.admission(january, resolved_period=period, operation=operation) is kept
    assert calculated == alone
    assert checked == iva_transaction_gate_issue(january, resolved_period=period, operation=operation)
    assert iva_admissions_of(repository) is None


def test_a_kept_iva_admission_serves_only_the_movement_and_period_it_was_made_for_and_no_later_store_state(
    repository: _InMemoryTransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    january = memoized_transaction("provider-row-1", date(_YEAR, 1, 15))
    read_again = january.model_copy()
    store = _Store(repository)
    store.reads.admit()
    admissions = iva_admissions_of(store.reads.transactions)
    assert admissions is not None
    first = admissions.admission(january, resolved_period=_quarter("1T"), operation=operation)

    other_period = admissions.admission(january, resolved_period=_quarter("2T"), operation=operation)
    other_read = admissions.admission(read_again, resolved_period=_quarter("1T"), operation=operation)
    store.epoch += 1
    store.reads.admit()
    after_a_write = admissions.admission(read_again, resolved_period=_quarter("1T"), operation=operation)

    assert other_period is not first
    assert other_read is not first
    assert after_a_write is not other_read
    assert after_a_write == other_read
