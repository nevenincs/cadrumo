"""Synthetic method-asset inputs for the installed public lifecycle journey."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import cast

from dev.acceptance.assets.oracles import first_year_machinery_constant_percentage
from dev.acceptance.assets.seeded_acquisition import SeededAcquisition

METHOD_ASSET_ID = "assets-tui-constant-percentage-machine"

#: Basis of the machine the ledger payment records and the register first names.
METHOD_ACQUISITION_BASIS = "2000.00"

#: File beside a child receipt that names the seeded acquisition payment and its invoice for that child.
ACQUISITION_SIDECAR_NAME = "acquisition.json"


# The corrected EUR 1,800 machinery basis at a 30% constant percentage.
METHOD_CORRECTED_FORECAST_AMOUNT = str(first_year_machinery_constant_percentage(Decimal("1800.00")))


def method_revision_json(*, acquisition: SeededAcquisition, in_service_year: int) -> str:
    """Build the machine's first revision, in service from 1 January of ``in_service_year``."""
    return json.dumps(
        {
            "asset_id": METHOD_ASSET_ID,
            "revision_number": 1,
            "acquisition": acquisition.lineage(),
            "acquisition_shape": "primary_purchase",
            "asset_kind": "material",
            "basis": {
                "stage": "business_allocated",
                "basis_amount": METHOD_ACQUISITION_BASIS,
                "non_deductible_iva": "0.00",
                "prior_allocation_provenance": "synthetic installed TUI allocation",
            },
            "in_service_date": f"{in_service_year}-01-01",
            "opening_history": {"status": "known", "accumulated_amount": "0.00"},
            "acquired_condition": "new",
            "amortization": {
                "regime": "normal",
                "method": "constant_percentage",
                "authority_class_key": "maquinaria",
            },
        },
        separators=(",", ":"),
    )


def method_correction_json(*, supersedes_revision_id: str, acquisition: SeededAcquisition, in_service_year: int) -> str:
    """Build a synthetic correction only after public inspection supplied its ID."""
    raw_document: object = json.loads(method_revision_json(acquisition=acquisition, in_service_year=in_service_year))
    if not isinstance(raw_document, dict):  # pragma: no cover - static fixture invariant
        raise RuntimeError("method installed-TUI fixture is not a JSON object")
    document = cast("dict[str, object]", raw_document)
    document["revision_number"] = 2
    document["supersedes_revision_id"] = supersedes_revision_id
    document["disposal"] = None
    document["basis"] = {
        "stage": "business_allocated",
        "basis_amount": "1800.00",
        "non_deductible_iva": "0.00",
        "prior_allocation_provenance": "synthetic corrected TUI allocation",
    }
    return json.dumps(document, separators=(",", ":"))


def write_acquisition_sidecar(directory: Path, acquisition: SeededAcquisition) -> None:
    """Hand the seeded acquisition payment and its invoice to a child process that cannot reach the CLI."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ACQUISITION_SIDECAR_NAME).write_text(
        json.dumps(acquisition.lineage(), separators=(",", ":")) + "\n", encoding="ascii", newline="\n"
    )


def read_acquisition_sidecar(directory: Path) -> SeededAcquisition:
    """Read the acquisition payment and invoice the parent seeded for this child."""
    raw: object = json.loads((directory / ACQUISITION_SIDECAR_NAME).read_text(encoding="ascii"))
    if not isinstance(raw, dict):
        raise ValueError("the acquisition sidecar does not hold an acquisition lineage")
    lineage = cast("dict[str, object]", raw)
    transaction_id, evidence_id, fingerprint = (
        lineage.get("observed_transaction_id"),
        lineage.get("invoice_evidence_id"),
        lineage.get("evidence_fingerprint"),
    )
    if not isinstance(transaction_id, str) or not isinstance(evidence_id, str) or not isinstance(fingerprint, str):
        raise ValueError("the acquisition sidecar does not hold an acquisition lineage")
    return SeededAcquisition(transaction_id=transaction_id, evidence_id=evidence_id, evidence_fingerprint=fingerprint)
