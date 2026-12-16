"""Restore lifecycle refusal and storage-resilience tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import restore_manual_transaction, stash_manual_transaction
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.errors import TransactionValidationError
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.models import TransactionCatalogue

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .ledger_action_persistence_support import (
    BUCKET_ID,
    create_manual_row,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_restore_refuses_an_already_active_transaction(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository, created = create_manual_row(
        secure_objects,
        description="already active row",
        idempotency_key="restore-active-refusal",
        amount=Decimal("50.00"),
        booked_date=date(2026, 5, 1),
        occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
        operation=pinned_operation_for_tests(),
    )

    with (
        pytest.raises(TransactionValidationError, match="already active"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
    ):
        restore_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    persisted = every_transaction(transaction_repository, operation=pinned_operation_for_tests()).get(
        created.ref.transaction_id
    )
    assert persisted is not None
    assert persisted.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert [event.event_type for event in event_repository.load().for_bucket(BUCKET_ID)] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
    ]


def test_restore_roundtrip_survives_storage_reload_and_breaks_on_corruption(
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
                description="roundtrip restore row",
                idempotency_key="restore-roundtrip",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        stash_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-A",
            reason="parked",
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 10, 0, tzinfo=UTC),
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        restore_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=created.ref.transaction_id,
            actor="operator-B",
            reason="restored",
            ports=ports,
            occurred_at=datetime(2026, 5, 3, 9, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    fresh_repository, _ = repositories(secure_objects)
    reloaded = every_transaction(fresh_repository, operation=pinned_operation_for_tests()).get(
        created.ref.transaction_id
    )
    assert reloaded is not None
    assert reloaded.lifecycle_state is TransactionLifecycleState.ACTIVE

    corrupted = reloaded.model_copy(update={"lifecycle_state": TransactionLifecycleState.STASHED})
    catalogue = every_transaction(fresh_repository, operation=pinned_operation_for_tests())
    fresh_repository.save(
        TransactionCatalogue.model_validate(
            {"transactions": {**dict(catalogue.transactions), corrupted.transaction_id: corrupted}},
        ),
        operation=pinned_operation_for_tests(),
    )
    poisoned_repository, _ = repositories(secure_objects)
    poisoned = every_transaction(poisoned_repository, operation=pinned_operation_for_tests()).get(
        created.ref.transaction_id
    )
    assert poisoned is not None
    assert poisoned.lifecycle_state is TransactionLifecycleState.STASHED
