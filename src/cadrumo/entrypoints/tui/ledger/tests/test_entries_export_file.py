"""The TUI's Export entries writes the person's file: its request runs through the real ledger export.

The screen builds the request from what the person typed; the registered
``ledger.export`` executor then writes the file from synthetic ledger rows.
The file is said in the workbench's language, with every figure in one form,
and carries no internal identifier.
"""

from __future__ import annotations

import asyncio
import csv
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import cast

import pytest
from pydantic import BaseModel
from textual.widgets import Button, Input

from .....application.ledger.action_ports import LedgerActionPorts
from .....application.ledger.export_operation import LedgerExportRequest, build_ledger_export_definition
from .....application.ledger.tests.bulk_classify_operation_support import PROFILE_ID
from .....application.ledger.tests.export_link_operation_support import Subject, own_accounts_without_any
from .....application.operations.models import OperationRequest
from .....core.config import override_settings
from .....core.external_constants import OutputLanguage
from .....core.operations import profile_operation_subject
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.models import Transaction, TransactionCatalogue
from ...tests.settling import settle
from ..entries_export import LedgerEntriesExportScreen
from .entries_door_fixtures import MemoryEntriesLedger, entries_controller
from .workspace_fixtures import WorkspaceHostApp

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


async def _request_from_the_screen(output: Path) -> LedgerExportRequest:
    """Type a destination into the TUI's Export entries, review and confirm; return what it sent."""
    ledger = MemoryEntriesLedger.with_entries(1)
    screen = LedgerEntriesExportScreen(entries_controller(), ledger.doors())
    async with WorkspaceHostApp(screen).run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        screen.query_one("#entries-export-path", Input).value = str(output)
        for button in ("entries-export-review", "entries-export-confirm"):
            screen.query_one(f"#{button}", Button).press()
            await settle(pilot)
    [request] = ledger.requested("export")
    return cast(LedgerExportRequest, request)


def _hand_entered(subject: Subject) -> Transaction:
    """A movement typed by hand as a whole number, beside the subject's imported one."""
    raw = subject.transaction.raw.model_copy(
        update={
            "provider_transaction_id": "hand-entered",
            "amount": Decimal("2420"),
            "counterparty": None,
            "description": "cobro a mano",
        }
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            "created_at": subject.transaction.created_at,
            "modified_at": subject.transaction.modified_at,
        }
    )


def test_the_tui_export_writes_a_readable_file_in_the_workbench_language(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    output = tmp_path / "libro.csv"
    with override_settings(cadrumo_output_language="es", cadrumo_active_profile=str(PROFILE_ID)):
        typed = asyncio.run(_request_from_the_screen(output))
        assert typed.output_language is OutputLanguage.ES

        subject = Subject(authority_operation)
        hand = _hand_entered(subject)
        subject.repository._catalogue = TransactionCatalogue.from_transactions(
            (subject.transaction, hand), authority=authority_operation
        )

        def ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerActionPorts:
            del bucket_id, operation
            return subject.ports

        definition = build_ledger_export_definition(ports, own_accounts_without_any)
        payload = typed.model_copy(update={"profile_id": PROFILE_ID})
        request = OperationRequest[BaseModel](
            definition_id=definition.definition_id,
            subject_ref=profile_operation_subject(str(PROFILE_ID)),
            payload=payload,
        )
        asyncio.run(definition.executor_factory.create().execute(request, subject.context(definition.definition_id)))

    text = output.read_text(encoding="utf-8-sig")
    rows = {row["Descripción"]: row for row in csv.DictReader(StringIO(text), delimiter=";")}
    imported, typed_by_hand = rows[subject.transaction.raw.description], rows["cobro a mano"]
    assert (imported["Importe"], typed_by_hand["Importe"]) == ("10,00", "2.420,00")
    assert (imported["Sentido"], typed_by_hand["Sentido"]) == ("Salida", "Entrada")
    assert imported["Contraparte"] == "Supplier SL"
    assert typed_by_hand["Contraparte"] == ""
    for internal in (str(PROFILE_ID), subject.transaction.transaction_id, hand.transaction_id, "ACTIVE", "INCOMING"):
        assert internal not in text
