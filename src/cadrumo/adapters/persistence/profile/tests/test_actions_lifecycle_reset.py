"""Manual ledger transaction reset lifecycle tests."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import reset_ledger_catalogue
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.errors import TransactionValidationError

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    purchase_invoice,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_reset_ledger_catalogue_clears_bucket_when_unblocked_and_emits_event(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    invoice_repository = InvoiceCatalogueRepository(objects=secure_objects)
    purchase_evidence = purchase_invoice()
    invoice_repository.save(build_invoice_catalogue((purchase_evidence,)), operation=operation)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        invoice_repository=invoice_repository,
    ) as ports:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="first reset row",
                purchase_invoice_evidence_id=purchase_evidence.invoice_id,
                idempotency_key="reset-first",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=operation,
        )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        second = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 3),
                amount=Decimal("30.00"),
                direction=TransactionDirection.OUTGOING,
                description="second reset row",
                idempotency_key="reset-second",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 31, tzinfo=UTC),
            operation=operation,
        )
    invoice_repository.save(
        build_invoice_catalogue(
            (purchase_evidence.model_copy(update={"linked_transaction_ids": (first.ref.transaction_id,)}),),
        ),
        operation=operation,
    )

    report = reset_ledger_catalogue(
        bucket_id=BUCKET_ID,
        actor="operator-A",
        reason="contaminated import batch",
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        invoice_repository=invoice_repository,
        work_unit_repository=WorkUnitCatalogueRepository(objects=secure_objects),
        calculation_repository=CalculationRevisionCatalogueRepository(objects=secure_objects),
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=operation,
    )

    assert report.reset is True
    assert report.removed_transaction_ids == tuple(sorted((first.ref.transaction_id, second.ref.transaction_id)))
    assert report.cascaded_purchase_invoice_evidence_ids == (purchase_evidence.invoice_id,)
    assert transaction_repository.load(operation=operation).transactions == {}
    detached = invoice_repository.load(operation=operation).get(purchase_evidence.invoice_id)
    assert detached is not None
    assert detached.linked_transaction_ids == ()
    # The two creates land at distinct instants (9:30/9:31) so they sort
    # first, in order. The detach, both removals, and the reset summary all
    # share the single reset instant (10:00), so their relative order is the
    # content-addressed event_id tie-break (bucket_event_order_key), not a
    # positional contract — only their multiset of types is.
    events = event_repository.load().for_bucket(BUCKET_ID)
    assert [event.event_type for event in events[:2]] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
        BucketEventType.LEDGER_TRANSACTION_CREATED,
    ]
    assert Counter(event.event_type for event in events[2:]) == Counter(
        {
            BucketEventType.PURCHASE_INVOICE_EVIDENCE_DETACHED: 1,
            BucketEventType.LEDGER_TRANSACTION_REMOVED: 2,
            BucketEventType.LEDGER_CATALOGUE_RESET: 1,
        },
    )
    reset_event = next(event for event in events if event.event_type is BucketEventType.LEDGER_CATALOGUE_RESET)
    assert reset_event.payload["removed_transaction_count"] == "2"
    assert reset_event.payload["reason"] == "contaminated import batch"


def test_reset_ledger_catalogue_clears_a_large_ledger_without_payload_overflow(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    """A reset on a realistic (10+ row) ledger must succeed and clear every row."""
    transaction_repository, event_repository = repositories(secure_objects)
    row_count = 12
    created_ids: list[str] = []
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        for index in range(row_count):
            created = create_manual_transaction(
                ManualLedgerTransactionCommand(
                    bucket_id=BUCKET_ID,
                    booked_date=date(2026, 5, 1),
                    amount=Decimal("10.00") + Decimal(index),
                    direction=TransactionDirection.OUTGOING,
                    description=f"bulk reset row {index}",
                    idempotency_key=f"bulk-reset-{index}",
                ),
                ports=ports,
                occurred_at=datetime(2026, 5, 4, 9, index, tzinfo=UTC),
                operation=operation,
            )
            created_ids.append(created.ref.transaction_id)

    assert len(transaction_repository.load(operation=operation).transactions) == row_count

    report = reset_ledger_catalogue(
        bucket_id=BUCKET_ID,
        actor="operator-A",
        reason="bulk wipe",
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        work_unit_repository=WorkUnitCatalogueRepository(objects=secure_objects),
        calculation_repository=CalculationRevisionCatalogueRepository(objects=secure_objects),
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=operation,
    )

    assert report.reset is True
    assert report.removed_transaction_ids == tuple(sorted(created_ids))
    assert transaction_repository.load(operation=operation).transactions == {}
    reset_events = [
        event
        for event in event_repository.load().for_bucket(BUCKET_ID)
        if event.event_type is BucketEventType.LEDGER_CATALOGUE_RESET
    ]
    assert len(reset_events) == 1
    assert reset_events[0].payload["removed_transaction_count"] == str(row_count)
    removed_events = [
        event
        for event in event_repository.load().for_bucket(BUCKET_ID)
        if event.event_type is BucketEventType.LEDGER_TRANSACTION_REMOVED
    ]
    assert {event.object_id for event in removed_events} == set(created_ids)


def test_reset_receipt_limit_refuses_before_catalogue_or_event_write(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="row retained after oversized receipt refusal",
                idempotency_key="reset-receipt-bound",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=operation,
        )
    before_transactions = transaction_repository.load(operation=operation)
    before_events = event_repository.load()

    with pytest.raises(TransactionValidationError, match="registered receipt limit"):
        reset_ledger_catalogue(
            bucket_id=BUCKET_ID,
            actor="operator-A",
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=WorkUnitCatalogueRepository(objects=secure_objects),
            calculation_repository=CalculationRevisionCatalogueRepository(objects=secure_objects),
            max_receipt_items=1,
            operation=operation,
        )

    assert transaction_repository.load(operation=operation) == before_transactions
    assert event_repository.load() == before_events
