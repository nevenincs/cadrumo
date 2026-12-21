"""Ledger reset at a scale beyond the receipt identity bound."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.actions_lifecycle import reset_ledger_catalogue
from cadrumo.application.ledger.models import LedgerSourceImportCommand
from cadrumo.application.ledger.removal_receipt_projection import MAX_LEDGER_REMOVAL_RECEIPT_ITEMS
from cadrumo.application.ledger.reset_operation import ledger_reset_operation_result
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .ledger_action_persistence_support import BUCKET_ID, import_ledger_source, repositories

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _statement(path: Path, rows: int) -> Path:
    lines = ["Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID"]
    lines.extend(
        f"{_HORIZON}-04-15,Vendor {index},Reference {index},-{index + 1}.00,EUR,scale-{index:05d}"
        for index in range(rows)
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_reset_beyond_receipt_bound_previews_and_commits_with_a_summarised_receipt(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    rows = MAX_LEDGER_REMOVAL_RECEIPT_ITEMS + 5
    transaction_repository, event_repository = repositories(secure_objects)
    statement = _statement(tmp_path / "scale.csv", rows)
    import_ledger_source(
        LedgerSourceImportCommand(bucket_id=BUCKET_ID, path=statement, provider="csv", actor="operator-A"),
        ports=build_ledger_import_ports(),
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        operation=operation,
    )
    assert len(every_transaction(transaction_repository, operation=operation).transactions) == rows

    def reset(*, dry_run: bool):
        return reset_ledger_catalogue(
            bucket_id=BUCKET_ID,
            actor="operator-A",
            reason="scale wipe",
            dry_run=dry_run,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            work_unit_repository=WorkUnitCatalogueRepository(objects=secure_objects),
            calculation_repository=CalculationRevisionCatalogueRepository(objects=secure_objects),
            occurred_at=datetime(_HORIZON, 5, 5, 10, 0, tzinfo=UTC),
            operation=operation,
        )

    started = time.perf_counter()
    preview = ledger_reset_operation_result(UUID(BUCKET_ID), reset(dry_run=True))
    preview_seconds = time.perf_counter() - started
    assert preview.report.removed_transaction_count == rows
    assert len(preview.report.removed_transaction_ids) == MAX_LEDGER_REMOVAL_RECEIPT_ITEMS
    assert preview.report.receipt_truncated is True
    assert every_transaction(transaction_repository, operation=operation).transactions

    started = time.perf_counter()
    committed = ledger_reset_operation_result(UUID(BUCKET_ID), reset(dry_run=False))
    commit_seconds = time.perf_counter() - started
    assert committed.report.reset is True
    assert committed.report.removed_transaction_count == rows
    assert committed.report.bucket_event_count == rows + 1
    assert len(committed.report.bucket_event_ids) == MAX_LEDGER_REMOVAL_RECEIPT_ITEMS
    assert committed.report.receipt_truncated is True
    assert every_transaction(transaction_repository, operation=operation).transactions == {}
    print(f"reset rows={rows} preview={preview_seconds:.2f}s commit={commit_seconds:.2f}s")
