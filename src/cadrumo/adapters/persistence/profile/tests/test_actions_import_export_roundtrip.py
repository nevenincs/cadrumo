"""Import/export roundtrip coverage for ledger transaction source columns."""

from __future__ import annotations

import csv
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
from cadrumo.domain.transactions.enums import TransactionDirection

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .....domain.transactions.ledger_walk import every_transaction
from .ledger_action_persistence_support import (
    BUCKET_ID,
    import_ledger_source,
    repositories,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_import_ledger_source_honors_explicit_direction_column_on_positive_amount_in_exports(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    statement = tmp_path / "explicit-direction.csv"
    statement.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID,direction,source_jurisdiction\n"
        "2026-04-17,French Vendor,FR expense,48.40,EUR,n26-fr-expense,OUTGOING,FR\n",
        encoding="utf-8",
    )

    imported = import_ledger_source(
        LedgerSourceImportCommand(bucket_id=BUCKET_ID, path=statement, provider="csv", actor="operator-A"),
        ports=build_ledger_import_ports(),
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        operation=pinned_operation_for_tests(),
    )
    exported = export_ledger_transactions(
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID, export_format=ExportSerializationFormat.CSV),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
        bucket_event_repository=event_repository,
        operation=_pinned_operation(),
    )

    assert imported.imported == 1
    (stored,) = every_transaction(transaction_repository, operation=pinned_operation_for_tests()).values()
    assert stored.raw.amount == Decimal("48.40")
    assert stored.direction is TransactionDirection.OUTGOING
    assert stored.source_jurisdiction == "FR"
    rows = tuple(csv.DictReader(StringIO(exported.payload.decode("utf-8-sig")), delimiter=";"))
    assert len(rows) == 1
    (row,) = rows
    assert row["Importe"] == "48,40"
    assert row["Sentido"] == "Salida"
    (reported,) = exported.rows
    assert reported.source_jurisdiction == "FR"
