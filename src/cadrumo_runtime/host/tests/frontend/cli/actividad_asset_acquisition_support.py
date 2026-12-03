"""Name a ledger payment as an asset's acquisition the way the operator's surfaces do.

An asset created over a ledger row must name the purchase evidence that row holds
and the fingerprint the ledger stores for it; creation refuses any other pair.
The acquisition candidates the register serves carry both, so a scenario reads
them from ``aeat app ledger actividad-asset acquisition-candidates`` instead of
inventing them.
"""

from __future__ import annotations

from cadrumo.domain.renta.actividad_asset.lifecycle import AcquisitionLineageReference
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from .cli_runner import invoke_cached_cli


def acquisition_lineage(transaction_id: str) -> AcquisitionLineageReference:
    """Return the lineage naming ``transaction_id`` with the evidence and fingerprint the register serves."""
    invoked = invoke_cached_cli(["--format", "json", "app", "ledger", "actividad-asset", "acquisition-candidates"])
    assert invoked.exit_code == 0, invoked.output
    payload = unwrap_schema_envelope(invoked.output)
    assert isinstance(payload, dict)
    (candidate,) = (item for item in payload["candidates"] if item["transaction_id"] == transaction_id)
    assert candidate["invoice_evidence_id"] is not None, candidate
    assert candidate["evidence_fingerprint"] is not None, candidate
    return AcquisitionLineageReference(
        observed_transaction_id=transaction_id,
        invoice_evidence_id=candidate["invoice_evidence_id"],
        evidence_fingerprint=candidate["evidence_fingerprint"],
    )
