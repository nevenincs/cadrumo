"""Manual ledger export guard and failure-mode tests."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.models import LedgerExportCommand, ManualLedgerTransactionCommand
from cadrumo.core.directory_scan import scan_directory
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import TransactionDirection

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .ledger_action_persistence_support import (
    BUCKET_ID,
    OTHER_BUCKET_ID,
    repositories,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_STALE_EXPORT_BYTES = b"STALE-BUT-COMPLETE-PRIOR-EXPORT\n"


def test_export_ledger_transactions_event_payload_stays_bounded_for_large_exports(
    secure_objects: SecureObjectRepository,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        for index in range(12):
            create_manual_transaction(
                ManualLedgerTransactionCommand(
                    bucket_id=BUCKET_ID,
                    booked_date=date(2026, 5, index + 1),
                    amount=Decimal("25.00"),
                    direction=TransactionDirection.OUTGOING,
                    description=f"export row {index:02d}",
                    idempotency_key=f"export-bulk-{index:02d}",
                ),
                ports=ports,
                occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
                operation=pinned_operation_for_tests(),
            )

    result = export_ledger_transactions(
        LedgerExportCommand(bucket_id=BUCKET_ID),
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    assert result.row_count == 12
    event = event_repository.load().for_bucket(BUCKET_ID)[-1]
    assert event.event_type is BucketEventType.LEDGER_TRANSACTION_EXPORTED
    assert "transaction_ids" not in event.payload
    assert event.payload["row_count"] == "12"
    assert len(event.payload["transaction_ids_sha256"]) == 64
    assert all(len(value) <= 500 for value in event.payload.values())


def test_export_ledger_transactions_reads_requested_bucket_only(secure_objects: SecureObjectRepository) -> None:
    repo_a, event_repo_a = repositories(secure_objects, bucket_id=BUCKET_ID)
    repo_b, event_repo_b = repositories(secure_objects, bucket_id=OTHER_BUCKET_ID)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=repo_a,
        bucket_event_repository=event_repo_a,
    ) as ports_a:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="bucket a row",
                idempotency_key="shared-key",
            ),
            ports=ports_a,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
    with ledger_ports_for_test(
        bucket_id=OTHER_BUCKET_ID,
        objects=secure_objects,
        transaction_repository=repo_b,
        bucket_event_repository=event_repo_b,
    ) as ports_b:
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=OTHER_BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="bucket b row",
                idempotency_key="shared-key",
            ),
            ports=ports_b,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    result = export_ledger_transactions(
        LedgerExportCommand(bucket_id=BUCKET_ID, export_format=ExportSerializationFormat.CSV),
        transaction_repository=repo_a,
        bucket_event_repository=event_repo_a,
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    assert result.row_count == 1
    assert result.rows[0].bucket_id == BUCKET_ID
    assert result.rows[0].transaction_id == first.ref.transaction_id
    assert b"bucket b row" not in result.payload
    assert [event.event_type for event in event_repo_b.load().for_bucket(OTHER_BUCKET_ID)] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
    ]


def test_export_ledger_transactions_writes_output_before_export_event(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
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
                booked_date=date(2026, 5, 1),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="export row",
                idempotency_key="export-output-before-event",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    with pytest.raises(OSError):
        export_ledger_transactions(
            LedgerExportCommand(bucket_id=BUCKET_ID, output_path=tmp_path),
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            occurred_at=datetime(2026, 5, 2, 9, 0, tzinfo=UTC),
            operation=_pinned_operation(),
        )

    assert [event.event_type for event in event_repository.load().for_bucket(BUCKET_ID)] == [
        BucketEventType.LEDGER_TRANSACTION_CREATED,
    ]
    assert scan_directory(tmp_path, pattern="*.tmp") == ()


def test_export_ledger_transactions_replaces_prior_export_atomically(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
) -> None:
    """A prior export file is swapped out, never overwritten in place.

    Whoever exports relies on the file under that name, so a torn write behind
    a name that already existed is the failure this pins. A hard link keeps
    a durable handle on the prior inode: an in-place write is observable
    through it, an atomic stage-and-replace is not. The successful write
    must still emit the export event.
    """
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
                booked_date=date(2026, 5, 1),
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="export row",
                idempotency_key="export-atomic-replace",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    output_path = tmp_path / "ledger-export.csv"
    output_path.write_bytes(_STALE_EXPORT_BYTES)
    witness = tmp_path / "ledger-export-witness.csv"
    os.link(output_path, witness)
    assert output_path.stat().st_ino == witness.stat().st_ino

    result = export_ledger_transactions(
        LedgerExportCommand(bucket_id=BUCKET_ID, output_path=output_path),
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 2, 9, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    assert output_path.read_bytes() == result.payload
    assert witness.read_bytes() == _STALE_EXPORT_BYTES
    assert output_path.stat().st_ino != witness.stat().st_ino
    assert scan_directory(tmp_path, pattern="*.tmp") == ()
    assert event_repository.load().for_bucket(BUCKET_ID)[-1].event_type is (BucketEventType.LEDGER_TRANSACTION_EXPORTED)
