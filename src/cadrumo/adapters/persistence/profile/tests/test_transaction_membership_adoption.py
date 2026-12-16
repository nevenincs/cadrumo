"""A bucket stored with an encrypted membership list is moved onto the ledger index without losing a row.

Buckets written before the index became the membership keep one encrypted
object listing their transaction ids, next to the per-transaction rows. The
first use of such a bucket replaces that list with index rows in a single
transaction, checked by count and by the SHA-256 of the sorted ids. These
tests build that earlier layout from real encrypted rows and drive the real
repository over it.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect

from .....core.hashing import sha256_hex
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction, TransactionCatalogue
from .....domain.transactions.repository import transaction_index_object_key
from ...storage.envelope.contract import Envelope
from ...storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transaction_row_contracts import TransactionMembershipIndex
from ..transactions import TransactionCatalogueRepository
from .date_index_inventory import all_date_index_rows, day_counted_rows, lose_ledger_index
from .test_transaction_date_index import dated_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET = "44444444-4444-4444-8444-444444444444"
_NAMESPACE = TRANSACTION_CATALOGUE_NAMESPACE.namespace
_ROW_COUNT = 40


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _rows() -> tuple[Transaction, ...]:
    return tuple(
        dated_transaction(
            provider_id=f"listed-row-{index}",
            filing_date=date(_anchor_year() - 2, 1 + index % 12, 1 + index % 27),
            amount=Decimal("10.00") + index,
            description=f"synthetic listed row {index}",
        )
        for index in range(_ROW_COUNT)
    )


def _store_as_membership_list(
    objects: SecureObjectRepository,
    rows: tuple[Transaction, ...],
    *,
    listed: tuple[str, ...] | None = None,
    operation: PinnedAuthorityOperation,
) -> None:
    """Leave ``rows`` stored as the earlier layout did: encrypted rows, one encrypted id list, no index."""
    TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects).save(
        TransactionCatalogue.from_transactions(rows, authority=operation), operation=operation
    )
    lose_ledger_index(objects, _BUCKET)
    ids = listed if listed is not None else tuple(sorted(row.transaction_id for row in rows))
    written_at = datetime(_anchor_year(), 6, 4, 12, 0, tzinfo=UTC)
    envelope = Envelope[TransactionMembershipIndex](
        schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        written_at=written_at,
        classification=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
        payload=TransactionMembershipIndex(transaction_ids=ids),
    )
    objects.save(
        namespace=_NAMESPACE,
        object_key=transaction_index_object_key(_BUCKET),
        classification=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
        schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        written_at=written_at,
        payload=envelope.model_dump_json().encode(),
    )
    with objects.guarded_session_scope() as session:
        session.exec_driver_sql(
            "create table if not exists transaction_date_index "
            "(id integer primary key, bucket_id text, transaction_id text, filing_date date)"
        )


def _id_digest(ids: Iterable[str]) -> str:
    return sha256_hex("\n".join(sorted(ids)).encode())


def _list_is_stored(objects: SecureObjectRepository) -> bool:
    return objects.exists(_NAMESPACE, transaction_index_object_key(_BUCKET))


def test_listed_rows_are_all_indexed_and_the_list_is_removed(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = _rows()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        _store_as_membership_list(objects, rows, operation=authority_operation)

        repository = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        repository.adopt_stored_layout(operation=authority_operation)
        loaded = every_transaction(repository, operation=authority_operation)
        indexed = all_date_index_rows(repository)
        counted = day_counted_rows(objects, _BUCKET)
        list_remains = _list_is_stored(objects)
        earlier_table_remains = sa_inspect(objects.engine).has_table("transaction_date_index")
        by_provider_id = repository.find_by_provider_transaction_id("listed-row-7", operation=authority_operation)

    assert len(loaded) == len(indexed) == counted == _ROW_COUNT
    assert _id_digest(indexed) == _id_digest(row.transaction_id for row in rows)
    assert dict(loaded.transactions) == {row.transaction_id: row for row in rows}, "no row may change in the move"
    assert not list_remains
    assert not earlier_table_remains
    assert by_provider_id == rows[7]


def test_a_second_use_changes_nothing(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    rows = _rows()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        _store_as_membership_list(objects, rows, operation=authority_operation)
        first = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        first.adopt_stored_layout(operation=authority_operation)
        every_transaction(first, operation=authority_operation)
        indexed_once = all_date_index_rows(first)
        revision_once = first.load_revision()
        writes: list[str] = []

        def record_write(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            if statement.split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE", "DROP"}:
                writes.append(statement)

        event.listen(objects.engine, "before_cursor_execute", record_write)
        try:
            second = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
            second.adopt_stored_layout(operation=authority_operation)
            loaded_again = every_transaction(second, operation=authority_operation)
        finally:
            event.remove(objects.engine, "before_cursor_execute", record_write)

        assert writes == []
        assert all_date_index_rows(second) == indexed_once
        assert second.load_revision() == revision_once
        assert len(loaded_again) == _ROW_COUNT


def test_a_failed_move_leaves_the_list_and_a_later_use_completes_it(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = _rows()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        _store_as_membership_list(objects, rows, operation=authority_operation)

        def fail_index_write(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            if statement.startswith("INSERT INTO ledger_transaction_index"):
                raise RuntimeError("injected index write failure")

        event.listen(objects.engine, "before_cursor_execute", fail_index_write)
        try:
            interrupted = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
            with pytest.raises(RuntimeError, match="injected index write failure"):
                interrupted.adopt_stored_layout(operation=authority_operation)
        finally:
            event.remove(objects.engine, "before_cursor_execute", fail_index_write)

        assert _list_is_stored(objects), "the list is removed only in the transaction that writes the index"
        assert all_date_index_rows(interrupted) == {}
        assert day_counted_rows(objects, _BUCKET) == 0

        resumed = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        resumed.adopt_stored_layout(operation=authority_operation)
        loaded = every_transaction(resumed, operation=authority_operation)

        assert {row.transaction_id for row in loaded.values()} == {row.transaction_id for row in rows}
        assert not _list_is_stored(objects)
        assert day_counted_rows(objects, _BUCKET) == _ROW_COUNT


def test_a_list_naming_a_row_that_is_not_stored_indexes_every_stored_row(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A listed id with no row was already skipped by every read; the move keeps exactly the readable ledger."""
    rows = _rows()
    listed = (*sorted(row.transaction_id for row in rows), "f" * 64)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        objects = profile.repository
        _store_as_membership_list(objects, rows, listed=listed, operation=authority_operation)

        repository = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        repository.adopt_stored_layout(operation=authority_operation)
        loaded = every_transaction(repository, operation=authority_operation)
        indexed = all_date_index_rows(repository)

    assert dict(loaded.transactions) == {row.transaction_id: row for row in rows}
    assert _id_digest(indexed) == _id_digest(row.transaction_id for row in rows)
