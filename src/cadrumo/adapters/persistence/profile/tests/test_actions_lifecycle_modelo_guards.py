"""Manual ledger lifecycle guards for finalized Modelo references."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import (
    archive_manual_transaction,
    remove_manual_transaction,
    reset_ledger_catalogue,
    restore_manual_transaction,
    stash_manual_transaction,
)
from cadrumo.application.ledger.manual_update import update_manual_transaction
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from cadrumo.domain.transactions.errors import TransactionValidationError
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    create_manual_row,
    persist_verified_revision_citing_transaction,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_finalized_modelo_reference_blocks_lifecycle_removal_prior_id_and_reset(
    secure_objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    transaction_repository, event_repository, restore_row = create_manual_row(
        secure_objects, description="modelo source row stashed", idempotency_key="restore-blocked", operation=operation
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        stash_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=restore_row.ref.transaction_id,
            actor="operator-A",
            reason="parked pending review",
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 9, 0, tzinfo=UTC),
        )
    _, _, remove_row = create_manual_row(
        secure_objects, description="modelo source row", idempotency_key="remove-blocked", operation=operation
    )
    _, _, lifecycle_row = create_manual_row(
        secure_objects, description="modelo source row", idempotency_key="lifecycle-blocked", operation=operation
    )
    _, _, prior_source_row = create_manual_row(
        secure_objects, description="modelo source row", idempotency_key="prior-id", operation=operation
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        updated_prior_row = update_manual_transaction(
            transaction_id=prior_source_row.ref.transaction_id,
            command=ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("35.00"),
                direction=TransactionDirection.OUTGOING,
                description="modelo source row corrected",
                idempotency_key="prior-id",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        )
    assert updated_prior_row.ref.transaction_id != prior_source_row.ref.transaction_id
    persist_verified_revision_citing_transaction(
        secure_objects,
        transaction_id=restore_row.ref.transaction_id,
        additional_transaction_ids=(
            remove_row.ref.transaction_id,
            lifecycle_row.ref.transaction_id,
            prior_source_row.ref.transaction_id,
        ),
        operation=operation,
    )
    work_unit_repository = WorkUnitCatalogueRepository(objects=secure_objects)
    calculation_repository = CalculationRevisionCatalogueRepository(objects=secure_objects)

    with (
        pytest.raises(TransactionValidationError, match="finalized modelo"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=work_unit_repository,
            calculation_repository=calculation_repository,
        ) as ports,
    ):
        restore_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=restore_row.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 6, 10, 0, tzinfo=UTC),
            operation=operation,
        )
    dry_run_removal = remove_manual_transaction(
        bucket_id=BUCKET_ID,
        transaction_id=remove_row.ref.transaction_id,
        actor="operator-A",
        dry_run=True,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        operation=operation,
    )
    assert dry_run_removal.blocking_modelo_references[0].modelo == "303"
    with pytest.raises(TransactionValidationError, match="finalized modelo"):
        remove_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=remove_row.ref.transaction_id,
            actor="operator-A",
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=work_unit_repository,
            calculation_repository=calculation_repository,
            operation=operation,
        )
    with (
        pytest.raises(TransactionValidationError, match="finalized modelo"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=work_unit_repository,
            calculation_repository=calculation_repository,
        ) as ports,
    ):
        archive_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=lifecycle_row.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        )
    with pytest.raises(TransactionValidationError, match="finalized modelo"):
        remove_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=updated_prior_row.ref.transaction_id,
            actor="operator-A",
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=work_unit_repository,
            calculation_repository=calculation_repository,
            operation=operation,
        )
    dry_run_reset = reset_ledger_catalogue(
        bucket_id=BUCKET_ID,
        actor="operator-A",
        dry_run=True,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        operation=operation,
    )
    assert dry_run_reset.blocking_modelo_references[0].modelo == "303"
    with pytest.raises(TransactionValidationError, match="finalized modelo"):
        reset_ledger_catalogue(
            bucket_id=BUCKET_ID,
            actor="operator-A",
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=work_unit_repository,
            calculation_repository=calculation_repository,
            operation=operation,
        )

    persisted = every_transaction(transaction_repository, operation=operation)
    persisted_restore_row = persisted.get(restore_row.ref.transaction_id)
    persisted_lifecycle_row = persisted.get(lifecycle_row.ref.transaction_id)
    assert persisted_restore_row is not None
    assert persisted_restore_row.lifecycle_state is TransactionLifecycleState.STASHED
    assert persisted.get(remove_row.ref.transaction_id) is not None
    assert persisted_lifecycle_row is not None
    assert persisted_lifecycle_row.lifecycle_state is TransactionLifecycleState.ACTIVE
    assert persisted.get(updated_prior_row.ref.transaction_id) is not None
    event_types = [event.event_type for event in event_repository.load().for_bucket(BUCKET_ID)]
    assert BucketEventType.LEDGER_TRANSACTION_RESTORED not in event_types
    assert BucketEventType.LEDGER_TRANSACTION_ARCHIVED not in event_types
    assert BucketEventType.LEDGER_TRANSACTION_REMOVED not in event_types
    assert BucketEventType.LEDGER_CATALOGUE_RESET not in event_types
