"""``aeat app ledger evidence verify`` reads a stored purchase invoice document through the runtime.

The check reaches the registered operation over the profile connection, records
what it found on the evidence record, and serves it to later reads.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .actividad_asset_acquisition_support import cli_result
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]


def test_verify_records_that_the_stored_document_reads(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="evidence verify") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        document = tmp_path / "factura.pdf"
        document.write_bytes(text_pdf_bytes(("Suministros Inventados SL", "Factura INV-0003", "Base 100,00")))
        evidence = str(cli_result(["app", "ledger", "evidence", "add", str(document)])["evidence_id"])

        verified = cli_result(["app", "ledger", "evidence", "verify", evidence])

        assert verified["evidence_id"] == evidence
        assert verified["readability"] == "readable"
        assert verified["document_shape"] == "pdf_text_layer"
        assert verified["bucket_event_ids"], verified
        viewed = cli_result(["app", "ledger", "evidence", "view", evidence])
        assert viewed["readability"] == "readable"
        assert viewed["readability_checked_at"] == verified["readability_checked_at"]
