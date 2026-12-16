"""Real-CLI coverage for ledger source-jurisdiction export fidelity."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_profile_backend_fixture

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_isolated_backend = runtime_profile_backend_fixture(
    settings_overrides={"cadrumo_output_language": "en"},
    profile_overrides={
        "taxpayer_type.fiscal_residency": "non_resident_irnr",
        "taxpayer_type.country_of_fiscal_residence": "GB",
        "taxpayer_type.representante_fiscal_nif": "12345678Z",
        "taxpayer_type.representante_fiscal_nombre": "Test Representative",
    },
)


def _add_manual_row(*, date: str, description: str, source_jurisdiction: str) -> str:
    result = invoke_cached_cli(
        [
            "--format",
            "json",
            "app",
            "ledger",
            "add",
            "--date",
            date,
            "--amount",
            "100.00",
            "--direction",
            "INCOMING",
            "--description",
            description,
            "--source-jurisdiction",
            source_jurisdiction,
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert isinstance(payload, dict), result.output
    body = payload.get("result")
    assert isinstance(body, dict), result.output
    transaction_id = body.get("transaction_id")
    assert isinstance(transaction_id, str), result.output
    return transaction_id


def _exported_jurisdictions(tmp_path: Path) -> dict[str, str]:
    """Each exported movement's description and source jurisdiction, read under the English headings."""
    output = tmp_path / "ledger-source-jurisdiction.csv"
    result = invoke_cached_cli(
        ["app", "ledger", "export", "--every-period", "--output", str(output), "--export-format", "csv"],
    )
    assert result.exit_code == 0, result.output
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    return {row["Description"]: row["Source jurisdiction"] for row in rows}


def test_non_resident_add_source_jurisdiction_reaches_canonical_exports(
    tmp_path: Path,
) -> None:
    """IRNR explicit source jurisdictions survive add through canonical export."""
    expected = {
        "Spanish-source rent": "ES",
        "German-source rent": "DE",
        "French-source rent": "FR",
    }
    for index, (description, jurisdiction) in enumerate(expected.items(), start=1):
        _add_manual_row(
            date=f"2026-04-0{index}",
            description=description,
            source_jurisdiction=jurisdiction,
        )

    assert _exported_jurisdictions(tmp_path) == expected


def test_import_csv_source_jurisdiction_reaches_canonical_exports(
    tmp_path: Path,
) -> None:
    """Canonical import rows with source_jurisdiction keep that provenance on export."""
    statement = tmp_path / "with-source-jurisdiction.csv"
    statement.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID,source_jurisdiction\n"
        "2026-04-01,Client ES,Spanish consulting,100.00,EUR,source-es,ES\n"
        "2026-04-02,Client GB,UK consulting,200.00,EUR,source-gb,GB\n",
        encoding="utf-8",
    )

    imported = invoke_cached_cli(["app", "ledger", "import", "--file", str(statement), "--provider", "csv"])
    assert imported.exit_code == 0, imported.output

    expected = {
        "Spanish consulting": "ES",
        "UK consulting": "GB",
    }
    assert _exported_jurisdictions(tmp_path) == expected
