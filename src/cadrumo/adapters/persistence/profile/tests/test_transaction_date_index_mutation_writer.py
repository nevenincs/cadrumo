"""Derived routing writes use actual admission and never confirm convergence as a write."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, event

from .....core.time.clock import now
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.transactions.models import TransactionCatalogue
from ...storage.errors import SecureObjectRevisionConflictError
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.tables import transaction_date_index_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transactions import TransactionCatalogueRepository
from .test_transaction_date_index import dated_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]
_BUCKET = "44444444-4444-4444-8444-444444444444"
_YEAR = filing_year_envelope().horizon


def _catalogue() -> TransactionCatalogue:
    row = dated_transaction(
        provider_id="admitted-index",
        filing_date=date(_YEAR, 2, 10),
        amount=Decimal("12.00"),
        description="synthetic routing fixture",
    )
    return TransactionCatalogue.from_transactions((row,))


@pytest.mark.parametrize("index_present", (True, False))
def test_non_routing_edit_preserves_index_state_and_reads_the_updated_row(tmp_path: Path, index_present: bool) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        repository = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        catalogue = _catalogue()
        repository.save(catalogue)
        current = next(iter(catalogue.values()))
        if not index_present:
            with profile.repository.guarded_session_scope() as session:
                session.execute(
                    delete(transaction_date_index_table).where(transaction_date_index_table.c.bucket_id == _BUCKET)
                )
        replacement = current.model_copy(update={"group_label": "Reviewed", "modified_at": now()})

        repository.replace_if_current_with_secure_object_writes(
            current=current, replacement=replacement, extra_writes=()
        )

        partition = repository.partition_by_date_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31))
        assert partition.index_complete is index_present
        assert partition.in_window.transactions[current.transaction_id] == replacement


def test_lazy_index_rebuild_is_admitted_once_and_unchanged_sync_is_a_noop(tmp_path: Path) -> None:
    admissions = 0

    def admitted(write: Callable[[], None]) -> None:
        nonlocal admissions
        write()
        admissions += 1

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        ordinary = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        catalogue = _catalogue()
        ordinary.save(catalogue)
        with profile.repository.guarded_session_scope() as session:
            session.execute(
                delete(transaction_date_index_table).where(transaction_date_index_table.c.bucket_id == _BUCKET)
            )
        objects = SecureObjectRepository(
            engine=profile.repository.engine,
            namespace_registry=profile.repository.namespace_registry,
            active_session_bucket_id=_BUCKET,
            require_secure_active_session=True,
            mutation_writer=admitted,
        )
        tracked = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        partition = tracked.partition_by_date_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31))
        assert partition.in_window == catalogue
        assert not partition.index_complete and admissions == 0
        tracked._sync_date_index(catalogue)
        assert admissions == 1
        assert tracked.partition_by_date_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31)).index_complete
        tracked._sync_date_index(catalogue)
        assert admissions == 1, "equal prepared maps must return without entering writer admission"


def test_concurrent_convergence_rejects_prepared_baseline_then_reloads_without_another_admission(
    tmp_path: Path,
) -> None:
    admissions = 0
    confirmed = 0
    conflicts: list[SecureObjectRevisionConflictError] = []
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        ordinary = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        catalogue = _catalogue()
        ordinary.save(catalogue)
        with profile.repository.guarded_session_scope() as session:
            session.execute(
                delete(transaction_date_index_table).where(transaction_date_index_table.c.bucket_id == _BUCKET)
            )

        def admitted(write: Callable[[], None]) -> None:
            nonlocal admissions, confirmed
            admissions += 1
            ordinary._sync_date_index(catalogue)
            try:
                write()
            except SecureObjectRevisionConflictError as conflict:
                conflicts.append(conflict)
                raise
            confirmed += 1

        objects = SecureObjectRepository(
            engine=profile.repository.engine,
            namespace_registry=profile.repository.namespace_registry,
            active_session_bucket_id=_BUCKET,
            require_secure_active_session=True,
            mutation_writer=admitted,
        )
        tracked = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        tracked._sync_date_index(catalogue)
        assert tracked.load_for_date_range(date(_YEAR, 1, 1), date(_YEAR, 3, 31)) == catalogue
    assert admissions == len(conflicts) == 1 and confirmed == 0


@pytest.mark.parametrize("fail_routing", (False, True))
def test_date_edit_is_atomic_and_never_opens_the_full_catalogue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_routing: bool
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        repo = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=profile.repository)
        catalogue = _catalogue()
        repo.save(catalogue)
        old = next(iter(catalogue))
        new = dated_transaction(
            provider_id="admitted-index",
            filing_date=date(_YEAR, 5, 5),
            amount=Decimal("12.00"),
            description="synthetic routing fixture",
        )

        def refuse_full_read():
            raise AssertionError("a single edit loaded the full ledger")

        monkeypatch.setattr(repo, "load", refuse_full_read)
        if fail_routing:

            def fault(_conn, _cursor, statement, _params, _context, _many):
                if statement.startswith("INSERT INTO transaction_date_index"):
                    raise RuntimeError("injected routing write failure")

            event.listen(profile.repository.engine, "before_cursor_execute", fault)
            try:
                with pytest.raises(RuntimeError, match="injected routing"):
                    repo.replace_if_current_with_secure_object_writes(old, new, ())
            finally:
                event.remove(profile.repository.engine, "before_cursor_execute", fault)
        else:
            repo.replace_if_current_with_secure_object_writes(old, new, ())
        expected = old if fail_routing else new
        assert repo.load_by_ids((old.transaction_id, new.transaction_id)).get(expected.transaction_id) == expected
        result = repo.load_date_page(date(_YEAR, 1, 1), date(_YEAR, 12, 31), descending=False, offset=0, limit=1)
        assert result == ((expected,), 1)
