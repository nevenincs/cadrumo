"""Derived routing writes use actual admission and never confirm convergence as a write."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event

from .....core.time.clock import now
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import TransactionCatalogue
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository
from .date_index_inventory import all_date_index_rows, day_counted_rows, lose_ledger_index
from .test_transaction_date_index import dated_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]
_BUCKET = "44444444-4444-4444-8444-444444444444"
_YEAR = filing_year_envelope().horizon


def _catalogue(*, authority: GovernedFactSource) -> TransactionCatalogue:
    row = dated_transaction(
        provider_id="admitted-index",
        filing_date=date(_YEAR, 2, 10),
        amount=Decimal("12.00"),
        description="synthetic routing fixture",
    )
    return TransactionCatalogue.from_transactions((row,), authority=authority)


@pytest.mark.parametrize("index_present", (True, False))
def test_non_routing_edit_reads_the_updated_row_with_a_written_or_a_rebuilt_index(
    tmp_path: Path, index_present: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        catalogue = _catalogue(authority=authority_operation)
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository).save(
            catalogue, operation=authority_operation
        )
        current = next(iter(catalogue.values()))
        if not index_present:
            lose_ledger_index(profile.repository, _BUCKET)
        replacement = current.model_copy(update={"group_label": "Reviewed", "modified_at": now()})
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)

        repository.replace_if_current_with_secure_object_writes(
            current=current, replacement=replacement, extra_writes=(), operation=authority_operation
        )

        partition = repository.partition_by_date_range(
            date(_YEAR, 1, 1), date(_YEAR, 3, 31), operation=authority_operation
        )
        assert partition.in_window.transactions[current.transaction_id] == replacement
        assert set(all_date_index_rows(repository)) == {current.transaction_id}
        assert day_counted_rows(profile.repository, _BUCKET) == 1


def _admitted_objects(
    objects: SecureObjectRepository, admitted: Callable[[Callable[[], None]], None]
) -> SecureObjectRepository:
    return SecureObjectRepository(
        engine=objects.engine,
        namespace_registry=objects.namespace_registry,
        active_session_bucket_id=_BUCKET,
        require_secure_active_session=True,
        mutation_writer=admitted,
    )


def test_index_rebuild_is_admitted_once_and_a_bucket_with_its_index_admits_nothing(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    admissions = 0

    def admitted(write: Callable[[], None]) -> None:
        nonlocal admissions
        write()
        admissions += 1

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        catalogue = _catalogue(authority=authority_operation)
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository).save(
            catalogue, operation=authority_operation
        )
        lose_ledger_index(profile.repository, _BUCKET)
        objects = _admitted_objects(profile.repository, admitted)

        tracked = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        tracked.adopt_stored_layout(operation=authority_operation)
        partition = tracked.partition_by_date_range(
            date(_YEAR, 1, 1), date(_YEAR, 3, 31), operation=authority_operation
        )
        assert partition.in_window == catalogue
        adopted = admissions
        assert adopted >= 1, "the rebuild is a write and goes through the writer admission"

        again = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        assert (
            again.partition_by_date_range(
                date(_YEAR, 1, 1), date(_YEAR, 3, 31), operation=authority_operation
            ).in_window
            == catalogue
        )
        assert every_transaction(again, operation=authority_operation) == catalogue
        assert admissions == adopted, "a bucket that has its index must not enter writer admission to read"


def test_a_rebuild_that_loses_the_race_writes_nothing_over_the_winner(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    admissions = 0
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        catalogue = _catalogue(authority=authority_operation)
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository).save(
            catalogue, operation=authority_operation
        )
        lose_ledger_index(profile.repository, _BUCKET)

        def admitted(write: Callable[[], None]) -> None:
            nonlocal admissions
            admissions += 1
            # Another process rebuilds the index after this one prepared its own rebuild.
            TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository).adopt_stored_layout(
                operation=authority_operation
            )
            write()

        tracked = TransactionCatalogueRepository(
            bucket_id=_BUCKET, objects=_admitted_objects(profile.repository, admitted)
        )
        tracked.adopt_stored_layout(operation=authority_operation)
        assert (
            tracked.load_for_date_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31), operation=authority_operation)
            == catalogue
        )
        assert set(all_date_index_rows(tracked)) == set(catalogue.transactions)
        assert day_counted_rows(profile.repository, _BUCKET) == 1, "the loser must not count the rows a second time"
    assert admissions == 1


@pytest.mark.parametrize("fail_routing", (False, True))
def test_date_edit_is_atomic_and_never_opens_the_full_catalogue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_routing: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        repo = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        catalogue = _catalogue(authority=authority_operation)
        repo.save(catalogue, operation=authority_operation)
        old = next(iter(catalogue.values()))
        new = dated_transaction(
            provider_id="admitted-index",
            filing_date=date(_YEAR, 5, 5),
            amount=Decimal("12.00"),
            description="synthetic routing fixture",
        )

        def refuse_full_read(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("a single edit loaded the full ledger")

        monkeypatch.setattr(repo, "iter_filed_pages", refuse_full_read)
        monkeypatch.setattr(repo, "_load_catalogue", refuse_full_read)
        if fail_routing:

            def fault(_conn, _cursor, statement, _params, _context, _many):
                if statement.startswith("INSERT INTO ledger_transaction_index"):
                    raise RuntimeError("injected routing write failure")

            event.listen(profile.repository.engine, "before_cursor_execute", fault)
            try:
                with pytest.raises(RuntimeError, match="injected routing"):
                    repo.replace_if_current_with_secure_object_writes(old, new, (), operation=authority_operation)
            finally:
                event.remove(profile.repository.engine, "before_cursor_execute", fault)
        else:
            repo.replace_if_current_with_secure_object_writes(old, new, (), operation=authority_operation)
        expected = old if fail_routing else new
        assert (
            repo.load_by_ids((old.transaction_id, new.transaction_id), operation=authority_operation).get(
                expected.transaction_id
            )
            == expected
        )
        result = repo.load_date_page(
            date(_YEAR, 1, 1), date(_YEAR, 12, 31), descending=False, after=None, limit=1, operation=authority_operation
        )
        assert result == ((expected,), 1)
