"""Archiving, stashing, restoring and excluding a transaction read and write its own row alone.

Each transition changes one stored transaction. These tests run the real
transitions over real encrypted storage with every whole-ledger read made to
fail, and check that no other stored row changes.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from .....application.ledger import actions_manual
from .....application.ledger.actions_lifecycle import (
    archive_manual_transaction,
    mark_transaction_reviewed_excluded,
    restore_manual_transaction,
    stash_manual_transaction,
)
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.transactions.enums import (
    BusinessClassification,
    TransactionDirection,
    TransactionLifecycleState,
)
from .....domain.transactions.errors import TransactionNotFoundError
from ...storage.sql.secure_objects import SecureObjectRepository
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_SEEDED = 40


def _anchor_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _occurred() -> datetime:
    return datetime(_anchor_year(), 5, 1, 8, 0, tzinfo=UTC)


def _seed(repository: TransactionCatalogueRepository, *, operation: PinnedAuthorityOperation) -> list[str]:
    rows = tuple(
        actions_manual.transaction_from_command(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(_anchor_year(), 1, 1) + timedelta(days=index),
                amount=Decimal("10.00") + index,
                direction=TransactionDirection.OUTGOING,
                description=f"synthetic row {index}",
                idempotency_key=f"seed-{index}",
            ),
            occurred_at=_occurred(),
            operation=operation,
        )
        for index in range(_SEEDED)
    )
    repository.insert_with_secure_object_writes(rows, (), operation=operation)
    return [row.transaction_id for row in rows]


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a lifecycle transition read the whole stored ledger")

    for reader in ("load", "load_revisioned", "load_fully_validated", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def test_each_transition_writes_its_own_row_and_reads_no_other(
    secure_objects: SecureObjectRepository, monkeypatch: pytest.MonkeyPatch, *, operation: PinnedAuthorityOperation
) -> None:
    transactions, events = repositories(secure_objects)
    seeded = _seed(transactions, operation=operation)
    others = transactions.load_by_ids(seeded[4:], operation=operation).transactions
    work_units = WorkUnitCatalogueRepository(objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    _refuse_whole_ledger_reads(transactions, monkeypatch)

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transactions,
        bucket_event_repository=events,
        work_unit_repository=work_units,
        calculation_repository=calculations,
    ) as ports:
        archived = archive_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[0], actor="synthetic-person", reason="duplicado", ports=ports
        )
        restored = restore_manual_transaction(
            bucket_id=BUCKET_ID,
            transaction_id=seeded[0],
            actor="synthetic-person",
            reason="era correcto",
            ports=ports,
            operation=operation,
        )
        stashed = stash_manual_transaction(
            bucket_id=BUCKET_ID, transaction_id=seeded[1], actor="synthetic-person", reason="pendiente", ports=ports
        )
        excluded = mark_transaction_reviewed_excluded(
            bucket_id=BUCKET_ID,
            transaction_id=seeded[2],
            actor="synthetic-person",
            reason="gasto personal",
            transaction_repository=transactions,
            bucket_event_repository=events,
            work_unit_repository=work_units,
            calculation_repository=calculations,
            operation=operation,
        )
        with pytest.raises(TransactionNotFoundError):
            archive_manual_transaction(
                bucket_id=BUCKET_ID, transaction_id="0" * 64, actor="synthetic-person", reason="no existe", ports=ports
            )

    stored = transactions.load_by_ids(seeded[:4], operation=operation).transactions
    assert archived.bucket_event_ids and restored.bucket_event_ids and stashed.bucket_event_ids
    assert stored[seeded[0]].lifecycle_state is TransactionLifecycleState.ACTIVE
    assert [entry.state for entry in stored[seeded[0]].lifecycle_lineage] == [
        TransactionLifecycleState.ARCHIVED,
        TransactionLifecycleState.ACTIVE,
    ]
    assert stored[seeded[1]].lifecycle_state is TransactionLifecycleState.STASHED
    assert stored[seeded[2]].business_classification is BusinessClassification.REVIEWED_EXCLUDED
    assert excluded.bucket_event_ids
    assert stored[seeded[3]].lifecycle_lineage == ()
    assert transactions.load_by_ids(seeded[4:], operation=operation).transactions == others
    recorded = events.load().events
    assert {*archived.bucket_event_ids, *restored.bucket_event_ids, *stashed.bucket_event_ids} <= set(recorded)
