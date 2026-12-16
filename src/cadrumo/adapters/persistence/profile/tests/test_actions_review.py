"""Manual ledger transaction application tests split by workflow."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import mark_transaction_reviewed_excluded, stash_manual_transaction
from cadrumo.application.ledger.manual_read import (
    get_manual_transaction,
    list_manual_transactions,
    summarize_manual_transactions,
)
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.application.ledger.review_projection import ledger_transaction_review_status
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.errors import TransactionNotFoundError
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    OTHER_BUCKET_ID,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_list_and_get_manual_transactions_read_the_requested_bucket_only(
    secure_objects: SecureObjectRepository,
) -> None:
    repo_a, event_repo = repositories(secure_objects, bucket_id=BUCKET_ID)
    repo_b, event_repo_b = repositories(secure_objects, bucket_id=OTHER_BUCKET_ID)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=repo_a,
        bucket_event_repository=event_repo,
    ) as ports:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="first bucket row",
                idempotency_key="first",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
    with ledger_ports_for_test(
        bucket_id=OTHER_BUCKET_ID,
        objects=secure_objects,
        transaction_repository=repo_b,
        bucket_event_repository=event_repo_b,
    ) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=OTHER_BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="other bucket row",
                idempotency_key="first",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=repo_a,
        bucket_event_repository=event_repo,
    ) as ports:
        listed = list_manual_transactions(
            bucket_id=BUCKET_ID,
            catalogue=every_transaction(repo_a, operation=pinned_operation_for_tests()),
        )
        fetched = get_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=first.ref.transaction_id,
            ports=ports,
            operation=pinned_operation_for_tests(),
        )
        with pytest.raises(TransactionNotFoundError):
            get_manual_transaction(
                bucket_id=BUCKET_ID, transaction_id="0" * 64, ports=ports, operation=pinned_operation_for_tests()
            )

    assert [item.ref.transaction_id for item in listed] == [first.ref.transaction_id]
    assert fetched.transaction.raw.description == "first bucket row"


def test_summarize_manual_transactions_reports_bucket_status_and_readiness(
    secure_objects: SecureObjectRepository,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects, bucket_id=BUCKET_ID)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        ready = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="ready row",
                business_classification=BusinessClassification.BUSINESS,
                category_id="material_oficina",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
                idempotency_key="ready-status",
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
        pending = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="pending row",
                idempotency_key="pending-status",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 2, 8, 0, tzinfo=UTC),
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
            transaction_id=pending.ref.transaction_id,
            actor="operator-A",
            ports=ports,
            occurred_at=datetime(2026, 5, 3, 8, 0, tzinfo=UTC),
        )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        report = summarize_manual_transactions(
            bucket_id=BUCKET_ID,
            period=Period.from_year_and_code(2026, "05"),
            ports=ports,
        )

    assert ledger_transaction_review_status(ready.transaction) == "reviewed"
    assert report.total_count == 2
    assert report.active_count == 1
    assert report.stashed_count == 1
    assert report.reviewed_count == 1
    assert report.pending_review_count == 0
    assert report.checked_transaction_count == 1
    # The reviewed expense holds no purchase invoice, so readiness names it: its cuota goes undeducted.
    assert report.readiness_issue_count == 1
    assert report.ready is False


def test_summarize_manual_transactions_counts_an_excluded_row_without_failing(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects, bucket_id=BUCKET_ID)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        excluded = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 4),
                amount=Decimal("40.00"),
                direction=TransactionDirection.OUTGOING,
                description="excluded row",
                idempotency_key="excluded-status",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 8, 0, tzinfo=UTC),
            operation=operation,
        )
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 5),
                amount=Decimal("15.00"),
                direction=TransactionDirection.OUTGOING,
                description="pending row",
                idempotency_key="pending-beside-excluded",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 5, 8, 0, tzinfo=UTC),
            operation=operation,
        )
        mark_transaction_reviewed_excluded(
            bucket_id=BUCKET_ID,
            transaction_id=excluded.ref.transaction_id,
            actor="operator-A",
            reason="private purchase",
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=ports.work_unit_repository,
            calculation_repository=ports.calculation_repository,
            occurred_at=datetime(2026, 5, 6, 8, 0, tzinfo=UTC),
            operation=operation,
        )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        report = summarize_manual_transactions(bucket_id=BUCKET_ID, ports=ports)

    assert report.active_count == 2
    assert report.pending_review_count == 1
    assert report.reviewed_count == 0
    assert report.skipped_count == 0
