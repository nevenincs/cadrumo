"""Encrypted persistence coverage for the transaction catalogue repository.

The application cache contract is covered by the inward application suite with
a domain-protocol fake.  This outer suite exercises the concrete encrypted SQL
repository directly, including round trips, addressed reads, date partitions,
and writes that replace the persisted catalogue.

See Also:
    :class:`~domain.transactions.TransactionCatalogueRepositoryProtocol`
        Repository port whose full, date-range, partition, and save methods the
        encrypted adapter implements.
    :class:`~domain.transactions.LedgerDatePartition`
        Period partition result returned for an exact ``(start, end)`` window.
    :mod:`~application.aggregation.renta_income_ledger`
        Cumulative M130/M100 income consumers that share period partitions.
    :mod:`~application.aggregation.renta_gasto_ledger`
        Companion M130 gasto consumer that requests the same cumulative window.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    TestRuntimeProfile,
    isolated_runtime_profile,
    reset_secure_object_store,
)
from cadrumo.application.modelo.tests.memoized_transaction_catalogue_support import (
    memoized_catalogue,
    memoized_transaction,
    memoized_transaction_ids,
)

from .....domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "51515151-5151-4151-9151-515151515151"


@pytest.fixture(scope="module")
def runtime_profile(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestRuntimeProfile]:
    with isolated_runtime_profile(
        tmp_path=tmp_path_factory.mktemp("memoized-transaction-catalogue"),
        bucket_id=_BUCKET_ID,
    ) as profile:
        yield profile


@pytest.fixture
def repository(runtime_profile: TestRuntimeProfile) -> TransactionCatalogueRepository:
    reset_secure_object_store(runtime_profile.repository)
    return _repository(runtime_profile)


def _repository(profile: TestRuntimeProfile) -> TransactionCatalogueRepository:
    return TransactionCatalogueRepository(bucket_id=profile.bucket_id, objects=profile.repository)


def test_load_round_trip_exposes_storage_changes(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    first_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    added_transaction = memoized_transaction("provider-row-2", date(2024, 2, 15))
    repository.save(
        memoized_catalogue(first_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    first_load = every_transaction(repository, operation=pinned_operation_for_tests())
    assert memoized_transaction_ids(first_load) == {first_transaction.transaction_id}

    _repository(runtime_profile).save(
        memoized_catalogue(first_transaction, added_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    repeated_load = every_transaction(repository, operation=pinned_operation_for_tests())

    assert memoized_transaction_ids(repeated_load) == {
        first_transaction.transaction_id,
        added_transaction.transaction_id,
    }


def test_date_range_reads_honor_exact_window(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    added_january_transaction = memoized_transaction("provider-row-2", date(2024, 1, 25))
    april_transaction = memoized_transaction("provider-row-3", date(2024, 4, 10))
    repository.save(
        memoized_catalogue(january_transaction, april_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    january_window = (date(2024, 1, 1), date(2024, 1, 31))

    first_january_load = repository.load_for_date_range(*january_window, operation=pinned_operation_for_tests())
    april_load = repository.load_for_date_range(
        date(2024, 4, 1), date(2024, 4, 30), operation=pinned_operation_for_tests()
    )

    assert memoized_transaction_ids(first_january_load) == {january_transaction.transaction_id}
    assert memoized_transaction_ids(april_load) == {april_transaction.transaction_id}

    _repository(runtime_profile).save(
        memoized_catalogue(
            january_transaction, added_january_transaction, april_transaction, authority=pinned_operation_for_tests()
        ),
        operation=pinned_operation_for_tests(),
    )
    repeated_january_load = repository.load_for_date_range(*january_window, operation=pinned_operation_for_tests())

    assert memoized_transaction_ids(repeated_january_load) == {
        january_transaction.transaction_id,
        added_january_transaction.transaction_id,
    }


def test_full_and_date_range_reads_select_their_respective_rows(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    february_transaction = memoized_transaction("provider-row-2", date(2024, 2, 15))
    repository.save(
        memoized_catalogue(january_transaction, february_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    full_load = every_transaction(repository, operation=pinned_operation_for_tests())
    february_load = repository.load_for_date_range(
        date(2024, 2, 1), date(2024, 2, 29), operation=pinned_operation_for_tests()
    )

    assert memoized_transaction_ids(full_load) == {
        january_transaction.transaction_id,
        february_transaction.transaction_id,
    }
    assert memoized_transaction_ids(february_load) == {february_transaction.transaction_id}


def test_targeted_id_reads_are_canonical_and_independent(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    first_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    second_transaction = memoized_transaction("provider-row-2", date(2024, 2, 15))
    added_transaction = memoized_transaction("provider-row-3", date(2024, 3, 15))
    repository.save(
        memoized_catalogue(first_transaction, second_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    first = repository.load_by_ids(
        (second_transaction.transaction_id, first_transaction.transaction_id), operation=pinned_operation_for_tests()
    )
    assert memoized_transaction_ids(first) == {first_transaction.transaction_id, second_transaction.transaction_id}

    _repository(runtime_profile).save(
        memoized_catalogue(
            first_transaction, second_transaction, added_transaction, authority=pinned_operation_for_tests()
        ),
        operation=pinned_operation_for_tests(),
    )
    repeated = repository.load_by_ids(
        (first_transaction.transaction_id, second_transaction.transaction_id), operation=pinned_operation_for_tests()
    )
    added = repository.load_by_ids((added_transaction.transaction_id,), operation=pinned_operation_for_tests())

    assert memoized_transaction_ids(repeated) == {first_transaction.transaction_id, second_transaction.transaction_id}
    assert memoized_transaction_ids(added) == {added_transaction.transaction_id}


def test_targeted_id_reads_match_the_current_persisted_partition(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    january_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    february_transaction = memoized_transaction("provider-row-2", date(2024, 2, 15))
    repository.save(
        memoized_catalogue(january_transaction, february_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    partition = repository.partition_by_date_range(
        date(2024, 1, 1), date(2024, 3, 31), operation=pinned_operation_for_tests()
    )
    targeted = repository.load_by_ids((january_transaction.transaction_id,), operation=pinned_operation_for_tests())

    assert memoized_transaction_ids(partition.in_window) == {
        january_transaction.transaction_id,
        february_transaction.transaction_id,
    }
    assert memoized_transaction_ids(targeted) == {january_transaction.transaction_id}

    updated_january = january_transaction.model_copy(update={"group_label": "externally-updated"})
    external_repository = _repository(runtime_profile)
    external_repository.save(
        memoized_catalogue(updated_january, february_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    refreshed = repository.load_by_ids((january_transaction.transaction_id,), operation=pinned_operation_for_tests())
    assert refreshed.transactions[january_transaction.transaction_id].group_label == "externally-updated"

    external_repository.save(
        memoized_catalogue(february_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    assert (
        memoized_transaction_ids(
            repository.load_by_ids((january_transaction.transaction_id,), operation=pinned_operation_for_tests())
        )
        == set()
    )


def test_partition_reads_honor_exact_window(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    """Partitioning retains every row while selecting the requested window."""
    january_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    added_january_transaction = memoized_transaction("provider-row-2", date(2024, 1, 25))
    april_transaction = memoized_transaction("provider-row-3", date(2024, 4, 10))
    repository.save(
        memoized_catalogue(january_transaction, april_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    january_window = (date(2024, 1, 1), date(2024, 1, 31))

    first_january_partition = repository.partition_by_date_range(
        *january_window, operation=pinned_operation_for_tests()
    )
    april_partition = repository.partition_by_date_range(
        date(2024, 4, 1), date(2024, 4, 30), operation=pinned_operation_for_tests()
    )

    assert memoized_transaction_ids(first_january_partition.in_window) == {january_transaction.transaction_id}
    assert memoized_transaction_ids(april_partition.in_window) == {april_transaction.transaction_id}

    _repository(runtime_profile).save(
        memoized_catalogue(
            january_transaction, added_january_transaction, april_transaction, authority=pinned_operation_for_tests()
        ),
        operation=pinned_operation_for_tests(),
    )
    repeated_january_partition = repository.partition_by_date_range(
        *january_window, operation=pinned_operation_for_tests()
    )

    assert memoized_transaction_ids(repeated_january_partition.in_window) == {
        january_transaction.transaction_id,
        added_january_transaction.transaction_id,
    }


def test_exists_save_and_bucket_id_are_exposed_by_concrete_repository(
    runtime_profile: TestRuntimeProfile,
    repository: TransactionCatalogueRepository,
) -> None:
    first_transaction = memoized_transaction("provider-row-1", date(2024, 1, 15))
    replacement_transaction = memoized_transaction("provider-row-2", date(2024, 3, 15))

    assert repository.bucket_id == runtime_profile.bucket_id
    assert repository.exists(operation=pinned_operation_for_tests()) is False

    repository.save(
        memoized_catalogue(first_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )
    assert repository.exists(operation=pinned_operation_for_tests()) is True

    march_window = (date(2024, 3, 1), date(2024, 3, 31))
    assert memoized_transaction_ids(every_transaction(repository, operation=pinned_operation_for_tests())) == {
        first_transaction.transaction_id
    }
    assert (
        memoized_transaction_ids(repository.load_for_date_range(*march_window, operation=pinned_operation_for_tests()))
        == set()
    )
    assert (
        memoized_transaction_ids(
            repository.partition_by_date_range(*march_window, operation=pinned_operation_for_tests()).in_window
        )
        == set()
    )
    assert memoized_transaction_ids(
        repository.load_by_ids((first_transaction.transaction_id,), operation=pinned_operation_for_tests())
    ) == {
        first_transaction.transaction_id,
    }

    repository.save(
        memoized_catalogue(replacement_transaction, authority=pinned_operation_for_tests()),
        operation=pinned_operation_for_tests(),
    )

    expected = {replacement_transaction.transaction_id}
    assert memoized_transaction_ids(every_transaction(repository, operation=pinned_operation_for_tests())) == expected
    assert (
        memoized_transaction_ids(repository.load_for_date_range(*march_window, operation=pinned_operation_for_tests()))
        == expected
    )
    assert (
        memoized_transaction_ids(
            repository.partition_by_date_range(*march_window, operation=pinned_operation_for_tests()).in_window
        )
        == expected
    )
    assert (
        memoized_transaction_ids(
            repository.load_by_ids((replacement_transaction.transaction_id,), operation=pinned_operation_for_tests())
        )
        == expected
    )
    assert (
        memoized_transaction_ids(
            repository.load_by_ids((first_transaction.transaction_id,), operation=pinned_operation_for_tests())
        )
        == set()
    )
