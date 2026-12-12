"""Real-CLI regression: ``ledger evidence add`` recognises the invoice number it stored.

Every case drives the real Typer CLI tree and a real encrypted bucket session.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cadrumo.core.type_adapters import STR_KEYED_MAPPING_ADAPTER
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
    assert record["invoice_number"] == "FR-2026-007"

    with scoped_cwd(tmp_path):
        listed = invoke(["--format", "json", "app", "ledger", "evidence", "list"])
    assert listed.exit_code == 0, listed.output
    assert [row["evidence_id"] for row in json.loads(listed.output)["result"]["items"]] == [record["evidence_id"]]


def _add(number: str, key: str) -> dict[str, object]:
    added = invoke(
        [
            "--format", "json", "app", "ledger", "evidence", "add", "factura.pdf",
            "--supplier", "Synthetic Supplier SL", "--invoice-number", number, "--idempotency-key", key,
        ]
    )  # fmt: skip
    assert added.exit_code == 0, added.output
    envelope = STR_KEYED_MAPPING_ADAPTER.validate_json(added.output)
    return STR_KEYED_MAPPING_ADAPTER.validate_python(envelope["result"])


def test_the_same_document_stated_again_as_the_same_invoice_is_the_evidence_already_held(tmp_path: Path) -> None:
    """The same bytes, supplier and number, typed in lower case under a new key, are recognised, not stored again."""
    (tmp_path / "factura.pdf").write_bytes(text_pdf_bytes(("synthetic received invoice",)))

    with scoped_cwd(tmp_path):
        first = _add("FAC-A-0042", "case-first")
        again = _add("fac-a-0042", "case-second")
        listed = invoke(["--format", "json", "app", "ledger", "evidence", "list"])
    assert listed.exit_code == 0, listed.output

    assert again["evidence_id"] == first["evidence_id"]
    assert again["invoice_number"] == "FAC-A-0042"
    rows = json.loads(listed.output)["result"]["items"]
    assert [row["evidence_id"] for row in rows] == [first["evidence_id"]]


def test_the_same_document_stated_as_another_invoice_of_its_supplier_is_refused(tmp_path: Path) -> None:
    """The bytes already held as one invoice, re-added with a conflicting fact, are refused and stored once."""
    (tmp_path / "factura.pdf").write_bytes(text_pdf_bytes(("synthetic received invoice",)))

    with scoped_cwd(tmp_path):
        _add("FAC-A-0042", "case-first")
        conflicting = invoke(
            [
                "--format", "json", "app", "ledger", "evidence", "add", "factura.pdf",
                "--supplier", "Another Supplier SL", "--invoice-number", "fac-a-0042",
            ]
        )  # fmt: skip
        listed = invoke(["--format", "json", "app", "ledger", "evidence", "list"])

    assert conflicting.exit_code != 0, conflicting.output
    assert len(json.loads(listed.output)["result"]["items"]) == 1
