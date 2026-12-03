"""The method-asset fixture names a real ledger payment and its invoice, and hands both across the process boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from dev.acceptance.assets.installed_method_fixture import (
    method_correction_json,
    method_revision_json,
    read_acquisition_sidecar,
    write_acquisition_sidecar,
)
from dev.acceptance.assets.seeded_acquisition import SeededAcquisition

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_ACQUISITION = SeededAcquisition(
    transaction_id="0123456789abcdef" * 4, evidence_id="5eed0f1nv01ce", evidence_fingerprint="fedcba9876543210" * 4
)
_YEAR = filing_year_envelope().horizon


def test_revision_and_correction_name_the_given_payment_and_its_invoice() -> None:
    first = json.loads(method_revision_json(acquisition=_ACQUISITION, in_service_year=_YEAR))
    corrected = json.loads(
        method_correction_json(supersedes_revision_id="f" * 64, acquisition=_ACQUISITION, in_service_year=_YEAR)
    )

    expected = {
        "observed_transaction_id": _ACQUISITION.transaction_id,
        "invoice_evidence_id": _ACQUISITION.evidence_id,
        "evidence_fingerprint": _ACQUISITION.evidence_fingerprint,
    }
    assert first["acquisition"] == expected
    assert corrected["acquisition"] == expected
    assert first["in_service_date"] == f"{_YEAR}-01-01"
    assert corrected["in_service_date"] == first["in_service_date"]
    assert corrected["basis"]["basis_amount"] == "1800.00"


def test_the_sidecar_round_trips_an_acquisition(tmp_path: Path) -> None:
    write_acquisition_sidecar(tmp_path / "child", _ACQUISITION)

    assert read_acquisition_sidecar(tmp_path / "child") == _ACQUISITION


@pytest.mark.parametrize(
    "lineage",
    [
        {"observed_transaction_id": "a" * 63, "invoice_evidence_id": "x", "evidence_fingerprint": "b" * 64},
        {"observed_transaction_id": "a" * 64, "invoice_evidence_id": " ", "evidence_fingerprint": "b" * 64},
        {"observed_transaction_id": "a" * 64, "invoice_evidence_id": "x", "evidence_fingerprint": "b" * 63},
        {"observed_transaction_id": "a" * 64, "invoice_evidence_id": "x"},
    ],
    ids=["short_payment", "blank_invoice", "short_fingerprint", "missing_fingerprint"],
)
def test_the_sidecar_refuses_anything_but_a_payment_with_its_invoice(tmp_path: Path, lineage: dict[str, str]) -> None:
    (tmp_path / "acquisition.json").write_text(json.dumps(lineage), encoding="ascii")

    with pytest.raises(ValueError, match=r"acquisition|purchase evidence"):
        read_acquisition_sidecar(tmp_path)
