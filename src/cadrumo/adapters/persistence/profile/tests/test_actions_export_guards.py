"""Manual ledger export guard and failure-mode tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import override

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.manual_read import LedgerSelectionNeedsPeriodError
from cadrumo.application.ledger.models import LedgerExportCommand, ManualLedgerTransactionCommand
from cadrumo.core.directory_scan import scan_directory
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import TransactionDirection

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....core.secure_object_write import SecureObjectWrite
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...profile.buckets import BucketEventHistoryRepository
from ...profile.transactions import TransactionCatalogueRepository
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
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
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
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID, export_format=ExportSerializationFormat.CSV),
        transaction_repository=repo_a,
        ledger_state=repo_a,
        bucket_event_repository=event_repo_a,
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    assert result.row_count == 1
    (exported,) = (
        event
        for event in event_repo_a.load().for_bucket(BUCKET_ID)
        if event.event_type is BucketEventType.LEDGER_TRANSACTION_EXPORTED
    )
    assert (
        exported.payload["first_transaction_id"] == exported.payload["last_transaction_id"] == first.ref.transaction_id
    )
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
            LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID, output_path=tmp_path),
            transaction_repository=transaction_repository,
            ledger_state=transaction_repository,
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
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID, output_path=output_path),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 2, 9, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    assert output_path.read_bytes() == result.payload
    assert witness.read_bytes() == _STALE_EXPORT_BYTES
    assert output_path.stat().st_ino != witness.stat().st_ino
    assert scan_directory(tmp_path, pattern="*.tmp") == ()
    assert event_repository.load().for_bucket(BUCKET_ID)[-1].event_type is (BucketEventType.LEDGER_TRANSACTION_EXPORTED)


class _NoWholeRead(TransactionCatalogueRepository):
    """The stored ledger with its whole-catalogue reads and writes refused, so an export can only read by period."""

    @override
    def iter_filed_pages(
        self,
        *,
        page_size: int,
        start: date = date.min,
        end: date = date.max,
        descending: bool = False,
        fully_validated: bool = False,
        operation: PinnedAuthorityOperation,
    ) -> Iterator[tuple[Transaction, ...]]:
        raise AssertionError("an export must not walk the whole ledger")

    @override
    def save_with_secure_object_writes(
        self,
        catalogue: TransactionCatalogue,
        extra_writes: tuple[SecureObjectWrite, ...],
        *,
        operation: PinnedAuthorityOperation,
    ) -> None:
        raise AssertionError("an export must not rewrite the whole ledger to record its event")


def _horizon() -> int:
    """The newest filing year the scoped authority supports, so the rows below need no year of their own."""
    return _pinned_operation().supported_filing_years().horizon


def _exported_at() -> datetime:
    return datetime(_horizon(), 5, 5, 10, 0, tzinfo=UTC)


def _two_years_of_rows(secure_objects: SecureObjectRepository) -> tuple[_NoWholeRead, BucketEventHistoryRepository]:
    stored, event_repository = repositories(secure_objects)
    horizon = _horizon()
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=stored,
        bucket_event_repository=event_repository,
    ) as ports:
        for booked in (date(horizon - 1, 3, 4), date(horizon, 3, 4)):
            create_manual_transaction(
                ManualLedgerTransactionCommand(
                    bucket_id=BUCKET_ID,
                    booked_date=booked,
                    amount=Decimal("25.00"),
                    direction=TransactionDirection.OUTGOING,
                    description=f"row of {booked.year}",
                    idempotency_key=f"export-year-{booked.year}",
                ),
                ports=ports,
                occurred_at=datetime(horizon, 5, 4, 9, 30, tzinfo=UTC),
                operation=pinned_operation_for_tests(),
            )
    return _NoWholeRead(bucket_id=BUCKET_ID, objects=secure_objects), event_repository


def test_an_export_of_every_period_reads_one_year_at_a_time_and_writes_every_row(
    secure_objects: SecureObjectRepository, tmp_path: Path
) -> None:
    repository, event_repository = _two_years_of_rows(secure_objects)

    result = export_ledger_transactions(
        LedgerExportCommand(
            bucket_id=BUCKET_ID,
            every_period=True,
            output_path=tmp_path / "ledger.csv",
            export_format=ExportSerializationFormat.CSV,
        ),
        transaction_repository=repository,
        ledger_state=repository,
        bucket_event_repository=event_repository,
        occurred_at=_exported_at(),
        operation=_pinned_operation(),
    )

    assert result.row_count == 2
    assert event_repository.load().for_bucket(BUCKET_ID)[-1].event_type is BucketEventType.LEDGER_TRANSACTION_EXPORTED


def test_an_export_of_one_period_writes_only_that_periods_rows(
    secure_objects: SecureObjectRepository, tmp_path: Path
) -> None:
    repository, event_repository = _two_years_of_rows(secure_objects)

    result = export_ledger_transactions(
        LedgerExportCommand(
            bucket_id=BUCKET_ID,
            period=Period.from_year_and_code(_horizon() - 1, "0A"),
            output_path=tmp_path / "ledger.csv",
            export_format=ExportSerializationFormat.CSV,
        ),
        transaction_repository=repository,
        ledger_state=repository,
        bucket_event_repository=event_repository,
        occurred_at=_exported_at(),
        operation=_pinned_operation(),
    )

    assert result.row_count == 1


def test_an_export_naming_no_period_is_refused_before_it_reads_or_writes(
    secure_objects: SecureObjectRepository, tmp_path: Path
) -> None:
    repository, event_repository = _two_years_of_rows(secure_objects)
    events_before = len(event_repository.load().for_bucket(BUCKET_ID))
    output = tmp_path / "ledger.csv"

    with pytest.raises(LedgerSelectionNeedsPeriodError):
        export_ledger_transactions(
            LedgerExportCommand(bucket_id=BUCKET_ID, output_path=output),
            transaction_repository=repository,
            ledger_state=repository,
            bucket_event_repository=event_repository,
            occurred_at=_exported_at(),
            operation=_pinned_operation(),
        )

    assert not output.exists()
    assert len(event_repository.load().for_bucket(BUCKET_ID)) == events_before
