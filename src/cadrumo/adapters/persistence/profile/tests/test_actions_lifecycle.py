"""Manual ledger transaction application tests split by workflow."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import archive_manual_transaction, stash_manual_transaction
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_archive_manual_transaction_records_lifecycle_lineage_and_event(secure_objects: SecureObjectRepository) -> None:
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
                idempotency_key="archive-row",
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

    persisted = every_transaction(transaction_repository, operation=pinned_operation_for_tests()).get(
        created.ref.transaction_id
    )
    assert persisted is not None
    assert persisted.lifecycle_state is TransactionLifecycleState.ARCHIVED
    assert persisted.lifecycle_lineage[-1].previous_state is TransactionLifecycleState.ACTIVE
    assert persisted.lifecycle_lineage[-1].state is TransactionLifecycleState.ARCHIVED
    assert persisted.lifecycle_lineage[-1].reason == "wrong account import"
    assert persisted.lifecycle_lineage[-1].bucket_event_id == archived.bucket_event_ids[0]
    events = event_repository.load().for_bucket(BUCKET_ID)
    assert [event.event_type for event in events] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
        BucketEventType.LEDGER_TRANSACTION_ARCHIVED,
    ]
    assert events[-1].payload["previous_lifecycle_state"] == "ACTIVE"
    assert events[-1].payload["lifecycle_state"] == "ARCHIVED"
    assert events[-1].payload["reason"] == "wrong account import"


def test_stash_manual_transaction_records_lifecycle_lineage_and_event(secure_objects: SecureObjectRepository) -> None:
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
                description="hold for later classification",
                idempotency_key="stash-row",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        stashed = stash_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            reason="needs supporting statement",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )

    persisted = every_transaction(transaction_repository, operation=pinned_operation_for_tests()).get(
        created.ref.transaction_id
    )
    assert persisted is not None
    assert persisted.lifecycle_state is TransactionLifecycleState.STASHED
    assert persisted.lifecycle_lineage[-1].state is TransactionLifecycleState.STASHED
    assert persisted.lifecycle_lineage[-1].bucket_event_id == stashed.bucket_event_ids[0]
    events = event_repository.load().for_bucket(BUCKET_ID)
    assert [event.event_type for event in events] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
        BucketEventType.LEDGER_TRANSACTION_STASHED,
    ]
    assert events[-1].payload["lifecycle_state"] == "STASHED"
