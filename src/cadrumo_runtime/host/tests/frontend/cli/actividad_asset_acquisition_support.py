"""Name a ledger payment as an asset's acquisition the way the operator's surfaces do.

An asset created over a ledger row must name the purchase evidence that row holds
and the fingerprint the ledger stores for it; creation refuses any other pair.
The acquisition candidates the register serves carry both, so a scenario reads
them from ``aeat app ledger actividad-asset acquisition-candidates`` instead of
inventing them.

The machine purchase below is the scenarios' common acquisition: its supplier
invoice is registered as evidence and the bank payment names it.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from click.testing import CliRunner, Result

from cadrumo.core.config import load_settings
from cadrumo.domain.renta.actividad_asset.lifecycle import AcquisitionLineageReference
from cadrumo.tests.cli_envelope import unwrap_schema_envelope
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .cli_runner import cadrumo_click_command, invoke_cached_cli, structured_result_channel

MACHINE_BASE = Decimal("1000.00")
MACHINE_IVA = Decimal("210.00")
MACHINE_PAID = Decimal("1210.00")
#: LIS art. 12.1.a table, "Maquinaria": 12 % maximum linear coefficient.
MACHINERY_LINEAR_COEFFICIENT = Decimal("0.12")
ASSET_CREATE_ARGS = ("app", "ledger", "actividad-asset", "create", "--asset-stdin")


def cli_result(arguments: list[str]) -> dict[str, Any]:
    """Run one JSON command that must succeed and return its result."""
    invoked = invoke_cached_cli(["--format", "json", *arguments])
    assert invoked.exit_code == 0, invoked.output
    payload = unwrap_schema_envelope(invoked.output)
    assert isinstance(payload, dict)
    return payload


def create_asset(revision_json: str, *, name: str) -> dict[str, Any]:
    """Create an asset through the CLI's protected stdin input."""
    invoked = invoke_asset_create(json.dumps({"revision": json.loads(revision_json), "descriptor": {"name": name}}))
    assert invoked.exit_code == 0, invoked.output
    payload = unwrap_schema_envelope(invoked.output)
    assert isinstance(payload, dict)
    return payload


def invoke_asset_create(stdin_payload: str) -> Result:
    """Supply the synthetic profile password and asset JSON on distinct pipes."""
    credential_reader, credential_writer = os.pipe()
    input_reader, input_writer = os.pipe()

    def write_input() -> None:
        with suppress(BrokenPipeError), os.fdopen(input_writer, "wb") as stream:
            stream.write(stdin_payload.encode("utf-8"))
            stream.flush()

    try:
        passphrase = load_settings().cadrumo_dev_test_database_password.get_secret_value()
        with os.fdopen(credential_writer, "wb") as stream:
            stream.write(json.dumps({"profile_passphrase": passphrase}).encode("utf-8"))
        with ThreadPoolExecutor(max_workers=1) as pool, os.fdopen(input_reader, "rb") as source:
            written = pool.submit(write_input)
            args = ["--format", "json", "--profile-secrets-fd", str(credential_reader), *ASSET_CREATE_ARGS]
            result = structured_result_channel(CliRunner().invoke(cadrumo_click_command(), args, input=source), args)
            source.close()
            written.result(timeout=5)
        assert passphrase not in result.output
        return result
    finally:
        with suppress(OSError):
            os.close(credential_reader)


def acquisition_lineage(transaction_id: str) -> AcquisitionLineageReference:
    """Return the lineage naming ``transaction_id`` with the evidence and fingerprint the register serves."""
    payload = cli_result(["app", "ledger", "actividad-asset", "acquisition-candidates"])
    (candidate,) = (item for item in payload["candidates"] if item["transaction_id"] == transaction_id)
    assert candidate["invoice_evidence_id"] is not None, candidate
    assert candidate["evidence_fingerprint"] is not None, candidate
    return AcquisitionLineageReference(
        observed_transaction_id=transaction_id,
        invoice_evidence_id=candidate["invoice_evidence_id"],
        evidence_fingerprint=candidate["evidence_fingerprint"],
    )


def machine_purchase(documents: Path, *, acquired_on: date, invoice_number: str = "MAQ-0001") -> str:
    """Register a machine's supplier invoice, book its payment against it, and return the payment's ledger id."""
    document = documents / f"factura-{invoice_number}.pdf"
    document.write_bytes(
        text_pdf_bytes(
            ("Maquinaria Sintetica SL", f"Factura {invoice_number}", "Base imponible 1.000,00", "IVA 21% 210,00"),
        ),
    )
    evidence = cli_result(
        [
            *("app", "ledger", "evidence", "add", str(document)),
            *("--supplier", "Maquinaria Sintetica SL", "--invoice-number", invoice_number),
            *("--invoice-date", acquired_on.isoformat(), "--taxable-base", str(MACHINE_BASE)),
            *("--iva-rate", "0.21", "--iva-amount", str(MACHINE_IVA)),
        ],
    )
    added = cli_result(
        [
            *("app", "ledger", "add", "--date", acquired_on.isoformat(), "--amount", str(MACHINE_PAID)),
            *("--direction", "OUTGOING", "--description", "Compra de maquinaria", "--classification", "BUSINESS"),
            *("--taxable-base", str(MACHINE_BASE), "--iva-rate", "0.21", "--iva-amount", str(MACHINE_IVA)),
            *("--iva-category", "domestic_general", "--deduction-kind", "domestic_current"),
            *("--category-id", "hardware_amortizable", "--purchase-invoice-evidence-id", str(evidence["evidence_id"])),
        ],
    )
    return str(added["transaction"]["transaction_id"])


def machine_revision(
    asset_id: str,
    transaction_id: str,
    *,
    in_service: date,
    basis_amount: Decimal = MACHINE_BASE,
) -> str:
    """Return the create-command JSON of a new machine bought with ``transaction_id``, depreciated linearly."""
    return json.dumps(
        {
            "asset_id": asset_id,
            "revision_number": 1,
            "acquisition": acquisition_lineage(transaction_id).model_dump(mode="json"),
            "acquisition_shape": "primary_purchase",
            "asset_kind": "material",
            "basis": {
                "stage": "business_allocated",
                "basis_amount": str(basis_amount),
                "non_deductible_iva": "0.00",
                "prior_allocation_provenance": "compra afecta al 100% a la actividad",
            },
            "in_service_date": in_service.isoformat(),
            "opening_history": {"status": "known", "accumulated_amount": "0.00"},
            "acquired_condition": "new",
            "amortization": {
                "regime": "normal",
                "method": "linear",
                "authority_class_key": "maquinaria",
                "linear_coefficient": str(MACHINERY_LINEAR_COEFFICIENT),
            },
        },
        separators=(",", ":"),
    )
