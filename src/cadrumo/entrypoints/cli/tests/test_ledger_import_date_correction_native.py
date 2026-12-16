"""Native ledger correction and statement replay against an isolated synthetic profile."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.ledger_walk import every_transaction
from ....domain.transactions.models import TransactionCatalogue, derive_transaction_id
from ....tests.cli_envelope import unwrap_cli_result
from ....tests.pdf_fixtures import text_pdf_bytes
from .cli_fixture_worlds import RegisteredCliProfile, cli_world_provider
from .native_profile_cli_support import invoke_native_cli, reauthenticate_native_profile

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]


def _ledger(profile: RegisteredCliProfile, *arguments: str) -> dict[str, Any]:
    result = invoke_native_cli(profile, "app", "ledger", *arguments)
    assert result.exit_code == 0, result.output
    return unwrap_cli_result(result)


def _catalogue(profile: RegisteredCliProfile, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
    bucket_id = reauthenticate_native_profile(profile, authority_operation=operation)
    return every_transaction(TransactionCatalogueRepository(bucket_id=bucket_id), operation=operation)


def test_native_imported_value_date_correction_keeps_statement_provenance_and_dedupes_replay(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    year = filing_year_envelope().horizon
    bank_operation_date = date(year, 3, 28)
    corrected_value_date = date(year, 3, 31)
    stated_value_date = date(year, 4, 1)
    booked_date = date(year, 4, 3)
    statement = tmp_path / "synthetic-statement.csv"
    statement.write_text(
        "Fecha movimiento;Fecha valor;Fecha de operación;Concepto;Importe;Moneda;Referencia\n"
        f"{booked_date};{stated_value_date};{bank_operation_date};Synthetic supplies;-121,00;EUR;SYNTH-01\n",
        encoding="utf-8",
    )
    evidence_path = tmp_path / "synthetic-receipt.pdf"
    evidence_path.write_bytes(text_pdf_bytes(("Synthetic Supplies SL", "Receipt SYNTH-R1", "Total 121.00 EUR")))
    import_args = ("import", "--file", str(statement), "--provider", "csv")

    with cli_world_provider().native_profile(tmp_path) as profile:
        profile.register(label="native-imported-date-correction", facts={})
        imported = _ledger(profile, *import_args)
        assert imported["imported"] == 1
        original_id = imported["imported_transaction_refs"][0]["transaction_id"]
        original = _catalogue(profile, authority_operation).get(original_id)
        assert original is not None
        assert original.raw.value_date == stated_value_date
        assert original.raw.raw_fields["Fecha de operación"] == str(bank_operation_date)
        assert original.operation_date is None
        assert original.import_fingerprint is not None

        evidence_id = _ledger(profile, "evidence", "add", str(evidence_path))["evidence_id"]
        _ledger(profile, "attach", original_id, "--purchase-invoice-evidence-id", evidence_id)
        attached = _catalogue(profile, authority_operation).get(original_id)
        assert attached is not None

        updated = _ledger(profile, "update", original_id, "--value-date", str(corrected_value_date))
        corrected_id = updated["transaction_id"]
        assert corrected_id != original_id
        viewed = _ledger(profile, "view", original_id)["transaction"]
        assert viewed["transaction_id"] == corrected_id
        assert viewed["date"] == viewed["value_date"] == str(corrected_value_date)
        assert viewed["booked_date"] == str(booked_date)
        assert viewed["operation_date"] is viewed["accrual_date"] is None
        assert viewed["purchase_invoice_evidence_id"] == evidence_id

        tracked = _ledger(profile, "track", original_id)
        assert tracked["source_filename"] == statement.name
        assert tracked["source_row_index"] == original.raw.provenance.source_row_index
        tracking = tracked["tracking"]
        assert tracking["created_event_id"] is None
        assert tracking["edit_lineage"][-1]["previous_transaction_id"] == original_id
        edit_event_id = tracking["edit_lineage"][-1]["bucket_event_id"]
        history = _ledger(profile, "history", original_id)
        assert history["transaction_id"] == corrected_id
        assert {event["event_id"] for event in history["items"]} >= {imported["bucket_event_ids"][0], edit_event_id}

        replayed = _ledger(profile, *import_args)
        assert (replayed["imported"], replayed["skipped"], replayed["bucket_event_ids"]) == (0, 1, [])
        stored = _catalogue(profile, authority_operation)
        assert len(stored.transactions) == 1
        corrected = stored.get(corrected_id)
        assert corrected is not None
        assert derive_transaction_id(corrected.raw) == corrected_id
        assert corrected.raw.value_date == corrected_value_date
        assert corrected.raw.provenance == original.raw.provenance
        assert corrected.raw.raw_fields == original.raw.raw_fields
        assert corrected.raw.provider_transaction_id == original.raw.provider_transaction_id == "SYNTH-01"
        assert corrected.raw.statement_reference == original.raw.statement_reference == "SYNTH-01"
        assert corrected.import_fingerprint == original.import_fingerprint
        assert corrected.evidence_provenance == attached.evidence_provenance
        assert corrected.edit_lineage[:-1] == attached.edit_lineage
