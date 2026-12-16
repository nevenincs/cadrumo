"""Manual ledger lifecycle refusal tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import archive_manual_transaction, stash_manual_transaction
from cadrumo.application.ledger.manual_update import update_manual_transaction
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.errors import TransactionValidationError
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_update_manual_transaction_rejects_archived_row_without_reactivating_it(
    secure_objects: SecureObjectRepository,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("50.00"),
                direction=TransactionDirection.OUTGOING,
                description="wrong account import",
                idempotency_key="archived-edit-refusal",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        archived = archive_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            reason="wrong account import",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    with (
        pytest.raises(TransactionValidationError, match="can be edited"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
    ):
        update_manual_transaction(
            transaction_id=created.ref.transaction_id,
            command=ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("60.00"),
                direction=TransactionDirection.OUTGOING,
                description="attempt to edit archived row",
                actor="operator-B",
                source_command="aeat app ledger update",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 3, 10, 0, tzinfo=UTC),
        )

    persisted = every_transaction(transaction_repository, operation=pinned_operation_for_tests()).get(
        created.ref.transaction_id
    )
    assert persisted is not None
    assert persisted.lifecycle_state is TransactionLifecycleState.ARCHIVED
    assert persisted.lifecycle_lineage[-1].bucket_event_id == archived.bucket_event_ids[0]
    assert [event.event_type for event in event_repository.load().for_bucket(BUCKET_ID)] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
        BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
    ]


def test_archive_and_stash_refuse_invalid_lifecycle_transitions(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("50.00"),
                direction=TransactionDirection.OUTGOING,
                description="wrong account import",
                idempotency_key="archive-stash-refusal",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        archive_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    with (
        pytest.raises(TransactionValidationError, match="already archived"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
    ):
        archive_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 3, 10, 0, tzinfo=UTC),
        )
    with (
        pytest.raises(TransactionValidationError, match="cannot be stashed"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
    ):
        stash_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 3, 10, 0, tzinfo=UTC),
        )

    assert [event.event_type for event in event_repository.load().for_bucket(BUCKET_ID)] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
        BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
    ]
