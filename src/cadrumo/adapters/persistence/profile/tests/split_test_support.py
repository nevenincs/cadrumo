"""Shared real setup for split transaction tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.core.iva_deduction_fact import IvaDeductionFactKind
from cadrumo.domain.transactions.enums import TransactionDirection

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation

BUCKET_ID = "24242424-2424-4424-8424-242424242424"


def repositories(objects: SecureObjectRepository, *, bucket_id: str = BUCKET_ID):
    return (
        TransactionCatalogueRepository(bucket_id=bucket_id, objects=objects),
        BucketEventHistoryRepository(objects=objects),
    )


def create_parent(
    objects: SecureObjectRepository,
    transaction_repository: TransactionCatalogueRepository,
    event_repository: BucketEventHistoryRepository,
    *,
    amount: Decimal = Decimal("100.00"),
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    deduction_fact_kind: IvaDeductionFactKind | None = None,
    operation: PinnedAuthorityOperation,
):
    command = ManualLedgerTransactionCommand(
        bucket_id=BUCKET_ID,
        booked_date=date(2026, 5, 2),
        amount=amount,
        direction=direction,
        counterparty="Vendor SL",
        description="materials",
        actor="operator-A",
        deduction_fact_kind=deduction_fact_kind,
    )
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        return create_manual_transaction(
            command, ports=ports, occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC), operation=operation
        )
