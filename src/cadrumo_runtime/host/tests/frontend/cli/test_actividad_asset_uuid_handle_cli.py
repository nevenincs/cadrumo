"""An asset registered under a minted UUID is addressed by the id the CLI prints.

The desktop mints an activity asset's id as a random UUID, the same shape as a
profile id. The CLI's output redaction reads the asset id by its field, so
``aeat app ledger actividad-asset list`` prints it as it is, in JSON and in
text, and the printed value drives ``plan``, ``forecast`` and ``claim``. The
profile's own id still prints as its placeholder.

The machine is bought through the ledger as an operator would: its supplier
invoice is registered as evidence, the payment names that evidence, and the
asset's lineage names the payment and the fingerprint the acquisition
candidates serve for it.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cadrumo.core.redaction.rules import CLI_PROFILE_ID_PLACEHOLDER
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.cli_envelope import unwrap_schema_envelope
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_LABEL = "uuid asset handle"
#: A synthetic version-4 UUID, as the desktop's asset form mints one.
_ASSET_ID = "5f0c2a4e-9b1d-4e7a-8c3f-2d6b7a1e9c04"
_YEAR = filing_year_envelope().horizon
_ACQUIRED_ON = date(_YEAR, 4, 5)
_BASE = Decimal("1000.00")
_IVA = Decimal("210.00")
_PAID = Decimal("1210.00")


def _json(arguments: list[str]) -> dict[str, Any]:
    invoked = invoke_cached_cli(["--format", "json", *arguments])
    assert invoked.exit_code == 0, invoked.output
    assert CLI_PROFILE_ID_PLACEHOLDER not in invoked.output, invoked.output
    payload = unwrap_schema_envelope(invoked.output)
    assert isinstance(payload, dict)
    return payload


def _machine_invoice(tmp_path: Path) -> str:
    document = tmp_path / "factura-maquinaria.pdf"
    document.write_bytes(
        text_pdf_bytes(("Maquinaria Sintetica SL", "Factura MAQ-0001", "Base imponible 1.000,00", "IVA 21% 210,00")),
    )
    evidence = _json(
        [
            *("app", "ledger", "evidence", "add", str(document)),
            *("--supplier", "Maquinaria Sintetica SL", "--invoice-number", "MAQ-0001"),
            *("--invoice-date", _ACQUIRED_ON.isoformat(), "--taxable-base", str(_BASE)),
            *("--iva-rate", "0.21", "--iva-amount", str(_IVA)),
        ],
    )
    return str(evidence["evidence_id"])


def _machine_payment(evidence_id: str) -> str:
    added = _json(
        [
            *("app", "ledger", "add", "--date", _ACQUIRED_ON.isoformat(), "--amount", str(_PAID)),
            *("--direction", "OUTGOING", "--description", "Compra de maquinaria", "--classification", "BUSINESS"),
            *("--taxable-base", str(_BASE), "--iva-rate", "0.21", "--iva-amount", str(_IVA)),
            *("--iva-category", "domestic_general", "--deduction-kind", "domestic_current"),
            *("--category-id", "hardware_amortizable", "--purchase-invoice-evidence-id", evidence_id),
        ],
    )
    return str(added["transaction"]["transaction_id"])


def _machine_revision(transaction_id: str) -> str:
    candidates = _json(["app", "ledger", "actividad-asset", "acquisition-candidates"])["candidates"]
    (candidate,) = (item for item in candidates if item["transaction_id"] == transaction_id)
    return json.dumps(
        {
            "asset_id": _ASSET_ID,
            "revision_number": 1,
            "acquisition": {
                "observed_transaction_id": transaction_id,
                "invoice_evidence_id": candidate["invoice_evidence_id"],
                "evidence_fingerprint": candidate["evidence_fingerprint"],
            },
            "acquisition_shape": "primary_purchase",
            "asset_kind": "material",
            "basis": {
                "stage": "business_allocated",
                "basis_amount": str(_BASE),
                "non_deductible_iva": "0.00",
                "prior_allocation_provenance": "compra afecta al 100% a la actividad",
            },
            "in_service_date": _ACQUIRED_ON.isoformat(),
            "opening_history": {"status": "known", "accumulated_amount": "0.00"},
            "acquired_condition": "new",
            # LIS art. 12.1.a table, "Maquinaria": 12 % maximum linear coefficient.
            "amortization": {
                "regime": "normal",
                "method": "linear",
                "authority_class_key": "maquinaria",
                "linear_coefficient": "0.12",
            },
        },
        separators=(",", ":"),
    )


def test_a_uuid_asset_id_prints_as_is_and_addresses_plan_forecast_and_claim(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label=_LABEL) as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        revision = _machine_revision(_machine_payment(_machine_invoice(tmp_path)))
        _json(["app", "ledger", "actividad-asset", "create", "--name", "Torno", revision])

        listed = _json(["app", "ledger", "actividad-asset", "list"])
        printed = [row["asset_id"] for row in listed["rows"]]
        assert printed == [_ASSET_ID]
        text_listing = invoke_cached_cli(["app", "ledger", "actividad-asset", "list"])
        assert text_listing.exit_code == 0, text_listing.output
        assert _ASSET_ID in text_listing.output
        assert CLI_PROFILE_ID_PLACEHOLDER not in text_listing.output

        (handle,) = printed
        assert _json(["app", "ledger", "actividad-asset", "plan", handle])["asset_id"] == _ASSET_ID
        forecast = _json(
            [
                *("app", "ledger", "actividad-asset", "forecast", handle),
                *("--covered-from", _ACQUIRED_ON.isoformat(), "--covered-until", date(_YEAR + 1, 1, 1).isoformat()),
            ],
        )
        assert forecast["asset_id"] == _ASSET_ID
        claimed = _json(["app", "ledger", "actividad-asset", "claim", json.dumps(forecast, separators=(",", ":"))])
        assert claimed["claim"]["asset_id"] == _ASSET_ID

        viewed = invoke_cached_cli(["--format", "json", "config", "profile", "view", _LABEL])
        assert viewed.exit_code == 0, viewed.output
        assert profile.bucket_id not in viewed.output
        view = unwrap_schema_envelope(viewed.output)
        assert isinstance(view, dict)
        assert view["profile_id"] == CLI_PROFILE_ID_PLACEHOLDER
