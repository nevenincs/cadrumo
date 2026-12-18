"""A statement row with no description and no counterparty is still a movement: imported, stored and exported."""

from __future__ import annotations

import csv
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.models import LedgerExportCommand, LedgerSourceImportCommand
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .....domain.calculations.registry.tests.authored_editions import latest_period_end
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, import_ledger_source, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _statement(tmp_path: Path) -> Path:
    """Write a statement whose second movement prints neither a description nor a counterparty."""
    day = latest_period_end() - timedelta(days=40)
    statement = tmp_path / "bank-blank-description.csv"
    statement.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID\n"
        f"{day.isoformat()},Client SL,Invoice 1,121.00,EUR,n26-described\n"
        f"{(day + timedelta(days=1)).isoformat()},,,-12.30,EUR,n26-undescribed\n",
        encoding="utf-8",
    )
    return statement


def test_a_movement_without_description_or_counterparty_imports_round_trips_and_exports(
    secure_objects: SecureObjectRepository, tmp_path: Path
) -> None:
    """The row is stored with an empty description, reads back unchanged, and exports with an empty cell."""
    operation = pinned_operation_for_tests()
    transaction_repository, event_repository = repositories(secure_objects)

    result = import_ledger_source(
        LedgerSourceImportCommand(path=_statement(tmp_path), provider="csv", bucket_id=BUCKET_ID),
        ports=build_ledger_import_ports(),
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        operation=operation,
    )
    assert result.rows == 2

    stored = every_transaction(transaction_repository, operation=operation)
    undescribed = [row for row in stored.transactions.values() if row.raw.amount == Decimal("12.30")]
    assert len(undescribed) == 1
    movement = undescribed[0]
    assert movement.raw.description == ""
    assert movement.raw.counterparty is None
    assert movement.direction is TransactionDirection.OUTGOING
    assert movement.raw.provenance.description_from_counterparty is False

    with (
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
        validating_governed_facts(ports.operation),
    ):
        exported = export_ledger_transactions(
            LedgerExportCommand(
                every_period=True,
                bucket_id=BUCKET_ID,
                export_format=ExportSerializationFormat.CSV,
                language=OutputLanguage.ES,
            ),
            transaction_repository=transaction_repository,
            ledger_state=transaction_repository,
            bucket_event_repository=event_repository,
            invoices=ports.invoice_repository.load(operation=ports.operation).invoices,
            operation=ports.operation,
        )

    rows = list(csv.DictReader(StringIO(exported.payload.decode("utf-8-sig")), delimiter=";"))
    assert len(rows) == 2
    described, blank = rows
    assert described["Descripción"] == "Invoice 1"
    assert blank["Descripción"] == ""
    assert blank["Contraparte"] == ""
