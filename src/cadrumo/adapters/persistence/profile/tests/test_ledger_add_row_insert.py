"""A manual ledger add writes its own row and never opens the stored ledger.

The add is guarded on its row and on its idempotency key, both checked through
the ledger index inside the transaction that writes the row, so its cost does
not depend on how many transactions the bucket already holds. These tests run
the real add over real encrypted storage, with the whole-ledger reads made to
fail, and count the encrypted rows each add reads.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event

from .....application.ledger import actions_manual
from .....application.ledger.actions_manual import PreparedManualTransaction
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....application.ledger.persistence_ports import LedgerPersistenceConflictError
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.errors import TransactionValidationError
from ...storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ..transactions import TransactionCatalogueRepository
from .date_index_inventory import all_date_index_rows, day_counted_rows
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_SEEDED = 60


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _command(index: int, *, key: str | None = None, amount: Decimal | None = None) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=date(_anchor_year(), 1, 1) + timedelta(days=index % 300),
        amount=amount if amount is not None else Decimal("10.00") + index,
        direction=TransactionDirection.OUTGOING,
        description=f"synthetic row {index}",
        idempotency_key=key,
    )


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> None:
    repository.insert_with_secure_object_writes(
        tuple(
            actions_manual.transaction_from_command(
                _command(index, key=f"seed-{index}"), occurred_at=_occurred(), operation=operation
            )
            for index in range(_SEEDED)
        ),
        (),
        operation=operation,
    )


@contextmanager
def _ledger_row_reads(objects: SecureObjectRepository) -> Generator[list[int]]:
    """Record how many ledger rows each read of the encrypted store asks for."""
    asked: list[int] = []

    def record(_conn: object, _cursor: object, statement: str, parameters: object, *_rest: object) -> None:
        text = " ".join(statement.lower().split())
        if not text.startswith("select") or "from secure_objects" not in text:
            return
        values = parameters if isinstance(parameters, (tuple, list)) else ()
        if TRANSACTION_CATALOGUE_NAMESPACE.namespace in values:
            asked.append(max(1, len(values) - 1))

    event.listen(objects.engine, "before_cursor_execute", record)
    try:
        yield asked
    finally:
        event.remove(objects.engine, "before_cursor_execute", record)


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a ledger add read the whole stored ledger")

    for reader in ("load", "load_revisioned", "load_fully_validated", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def test_an_add_writes_its_row_index_and_event_without_reading_the_stored_ledger(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    revision_before = transactions.load_revision()
    _refuse_whole_ledger_reads(transactions, monkeypatch)
    with (
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transactions,
            bucket_event_repository=events,
        ) as ports,
        _ledger_row_reads(secure_objects) as asked,
    ):
        prepared = actions_manual.prepare_manual_transaction(
            _command(1000, key="added"), ports=ports, occurred_at=_occurred(), require_revision_guard=True
        )
        assert isinstance(prepared, PreparedManualTransaction)
        result = actions_manual.commit_manual_transaction(prepared, ports=ports, operation=authority_operation)

    added_id = prepared.transaction.transaction_id
    reader = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    assert reader.load_by_ids([added_id], operation=authority_operation).get(added_id) == prepared.transaction
    assert len(all_date_index_rows(reader)) == day_counted_rows(secure_objects, BUCKET_ID) == _SEEDED + 1
    assert reader.load_revision() != revision_before
    assert set(events.load().events) == set(result.bucket_event_ids)
    assert asked and sum(asked) <= 2, f"an add over {_SEEDED} stored rows asked the store for {asked} ledger rows"


def test_a_retry_of_a_stored_key_returns_the_stored_row_and_writes_nothing(
    secure_objects: SecureObjectRepository,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    transactions, events = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    _refuse_whole_ledger_reads(transactions, monkeypatch)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transactions,
        bucket_event_repository=events,
    ) as ports:
        first = actions_manual.prepare_manual_transaction(
            _command(1000, key="retried"), ports=ports, occurred_at=_occurred(), require_revision_guard=True
        )
        assert isinstance(first, PreparedManualTransaction)
        stored = actions_manual.commit_manual_transaction(first, ports=ports, operation=authority_operation)
        revision_after_add = transactions.load_revision()

        retried = actions_manual.prepare_manual_transaction(
            _command(1000, key="retried"),
            ports=ports,
            occurred_at=_occurred() + timedelta(hours=3),
            require_revision_guard=True,
        )

        assert not isinstance(retried, PreparedManualTransaction)
        assert retried.transaction == stored.transaction
        assert retried.bucket_event_ids == ()
        assert transactions.load_revision() == revision_after_add

        with pytest.raises(TransactionValidationError) as refused:
            actions_manual.prepare_manual_transaction(
                _command(1000, key="retried", amount=Decimal("77.00")),
                ports=ports,
                occurred_at=_occurred(),
                require_revision_guard=True,
            )
    assert refused.value.translated_message == "application.ledger.errors.idempotency_key_conflict"
    assert day_counted_rows(secure_objects, BUCKET_ID) == _SEEDED + 1


def test_two_adds_of_one_key_prepared_together_store_one_row(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transactions,
        bucket_event_repository=events,
    ) as ports:
        winner = actions_manual.prepare_manual_transaction(
            _command(1000, key="raced"), ports=ports, occurred_at=_occurred(), require_revision_guard=True
        )
        loser = actions_manual.prepare_manual_transaction(
            _command(1000, key="raced", amount=Decimal("55.00")),
            ports=ports,
            occurred_at=_occurred(),
            require_revision_guard=True,
        )
        assert isinstance(winner, PreparedManualTransaction) and isinstance(loser, PreparedManualTransaction)
        assert winner.transaction.transaction_id != loser.transaction.transaction_id, (
            "the two rows must differ in id, or the row guard alone would refuse the second"
        )
        stored = actions_manual.commit_manual_transaction(winner, ports=ports, operation=authority_operation)
        events_after_winner = set(events.load().events)

        with pytest.raises(LedgerPersistenceConflictError):
            actions_manual.commit_manual_transaction(loser, ports=ports, operation=authority_operation)

        retried = actions_manual.prepare_manual_transaction(
            _command(1000, key="raced"), ports=ports, occurred_at=_occurred(), require_revision_guard=True
        )

    reader = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    assert not isinstance(retried, PreparedManualTransaction)
    assert retried.transaction == stored.transaction
    assert day_counted_rows(secure_objects, BUCKET_ID) == len(all_date_index_rows(reader)) == _SEEDED + 1
    assert loser.transaction.transaction_id not in reader.load_by_ids(
        [loser.transaction.transaction_id], operation=authority_operation
    )
    assert set(events.load().events) == events_after_winner, "the refused add must not leave its event behind"


def test_a_row_insert_refuses_a_stored_transaction_id_and_keeps_the_stored_row(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transactions, _events = repositories(secure_objects)
    _seed(transactions, operation=authority_operation)
    stored = actions_manual.transaction_from_command(
        _command(3, key="seed-3"), occurred_at=_occurred(), operation=authority_operation
    )
    fresh = actions_manual.transaction_from_command(
        _command(2000, key="fresh"), occurred_at=_occurred(), operation=authority_operation
    )
    revision_before = transactions.load_revision()

    with pytest.raises(LedgerPersistenceConflictError):
        transactions.insert_with_secure_object_writes((fresh, stored), (), operation=authority_operation)

    reader = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=secure_objects)
    assert reader.load_revision() == revision_before
    assert fresh.transaction_id not in reader.load_by_ids([fresh.transaction_id], operation=authority_operation), (
        "the batch is all or nothing"
    )
    assert (
        reader.load_by_ids([stored.transaction_id], operation=authority_operation).get(stored.transaction_id) == stored
    )
    assert day_counted_rows(secure_objects, BUCKET_ID) == _SEEDED
