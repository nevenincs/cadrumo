"""Manual ledger export lifecycle filtering tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.actions_lifecycle import stash_manual_transaction
from cadrumo.application.ledger.models import LedgerExportCommand, ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import TransactionDirection

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_export_ledger_transactions_excludes_inactive_rows_by_default(secure_objects: SecureObjectRepository) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        active = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("250.00"),
                direction=TransactionDirection.INCOMING,
                description="client payment",
                idempotency_key="export-active",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        inactive = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="stashed payment",
                idempotency_key="export-inactive",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 31, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        stash_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=inactive.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 9, 0, tzinfo=UTC),
        )

    active_only = export_ledger_transactions(
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )
    with_inactive = export_ledger_transactions(
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID, include_inactive=True),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 5, 10, 1, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    active_event, with_inactive_event = (
        event
        for event in event_repository.load().for_bucket(BUCKET_ID)
        if event.event_type is BucketEventType.LEDGER_TRANSACTION_EXPORTED
    )
    assert (active_only.row_count, with_inactive.row_count) == (1, 2)
    assert active_event.payload["first_transaction_id"] == active_event.payload["last_transaction_id"]
    assert active_event.payload["first_transaction_id"] == active.ref.transaction_id
    assert with_inactive_event.payload["first_transaction_id"] == active.ref.transaction_id
    assert with_inactive_event.payload["last_transaction_id"] == inactive.ref.transaction_id
