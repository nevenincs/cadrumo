"""Real-CLI regression: ``ledger evidence add`` recognises the invoice number it stored.

Every case drives the real Typer CLI tree and a real encrypted bucket session.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cadrumo.domain.invoices.payload_normalisation import canonical_invoice_number
from cadrumo.tests.env_scope import scoped_cwd
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .ledger_ux_support import invoke, ledger_ux_bucket_session

__all__ = ["ledger_ux_bucket_session"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def test_a_lower_case_received_invoice_number_is_added_and_read_back_as_stored(tmp_path: Path) -> None:
    """A received invoice number typed in lower case is saved and reported as saved, never as refused."""
    (tmp_path / "factura.pdf").write_bytes(text_pdf_bytes(("synthetic received invoice",)))

    with scoped_cwd(tmp_path):
        added = invoke(
            [
                "--format", "json", "app", "ledger", "evidence", "add", "factura.pdf",
                "--supplier", "Synthetic Supplier SL", "--invoice-number", "fr-2026-007",
            ]
        )  # fmt: skip
    assert added.exit_code == 0, added.output

    record = json.loads(added.output)["result"]
    assert canonical_invoice_number(record["invoice_number"]) == "FR-2026-007"

    with scoped_cwd(tmp_path):
        listed = invoke(["--format", "json", "app", "ledger", "evidence", "list"])
    assert listed.exit_code == 0, listed.output
    assert [row["evidence_id"] for row in json.loads(listed.output)["result"]["rows"]] == [record["evidence_id"]]
