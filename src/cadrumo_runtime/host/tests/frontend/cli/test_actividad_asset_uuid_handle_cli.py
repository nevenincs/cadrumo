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
from pathlib import Path
from typing import Any

import pytest

from cadrumo.adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
from cadrumo.core.i18n.render import tr
from cadrumo.core.redaction.rules import CLI_PROFILE_ID_PLACEHOLDER
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.cli_envelope import require_error_document, unwrap_schema_envelope
from cadrumo.tests.subprocess_cli import run_subprocess_cli_harness

from .actividad_asset_acquisition_support import (
    ASSET_CREATE_ARGS,
    create_asset,
    invoke_asset_create,
    machine_purchase,
    machine_revision,
)
from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_LABEL = "uuid asset handle"
#: A synthetic version-4 UUID, as the desktop's asset form mints one.
_ASSET_ID = "5f0c2a4e-9b1d-4e7a-8c3f-2d6b7a1e9c04"
_YEAR = filing_year_envelope().horizon
_ACQUIRED_ON = date(_YEAR, 4, 5)
_PRIVATE_DESCRIPTION = "synthetic-private-asset-description"
_PRIVATE_SUPPLIER_TAX_ID = "SYNTHETIC-SUPPLIER-TAX-ID"


def _json(arguments: list[str]) -> dict[str, Any]:
    invoked = invoke_cached_cli(["--format", "json", *arguments])
    assert invoked.exit_code == 0, invoked.output
    assert CLI_PROFILE_ID_PLACEHOLDER not in invoked.output, invoked.output
    payload = unwrap_schema_envelope(invoked.output)
    assert isinstance(payload, dict)
    return payload


def test_a_uuid_asset_id_prints_as_is_and_addresses_plan_forecast_and_claim(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label=_LABEL) as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        payment = machine_purchase(tmp_path, acquired_on=_ACQUIRED_ON)
        revision = machine_revision(_ASSET_ID, payment, in_service=_ACQUIRED_ON)
        create_asset(revision, name="Torno")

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


@pytest.mark.parametrize("output_format", ["text", "json"])
@pytest.mark.parametrize(
    "legacy_operand",
    [f'{{"description":"{_PRIVATE_DESCRIPTION}"}}', f"--supplier-tax-id={_PRIVATE_SUPPLIER_TAX_ID}"],
)
def test_create_console_does_not_quote_legacy_argv(tmp_path: Path, output_format: str, legacy_operand: str) -> None:
    result = run_subprocess_cli_harness(
        'import sys; sys.argv[0] = "aeat"\n'
        "from cadrumo_runtime.host.frontend.cli.bootstrap import console_main\nconsole_main()",
        ("--language", "en", "--format", output_format, *ASSET_CREATE_ARGS[:-1], legacy_operand),
        env_strip_prefixes=("AEAT_", "PYTEST_", "CADRUMO_"),
        extra_env={"CADRUMO_STORAGE_ROOT": str(tmp_path)},
        cwd=tmp_path,
        timeout=30,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "Use --asset-stdin" in result.stderr
    assert _PRIVATE_DESCRIPTION not in result.stderr
    assert _PRIVATE_SUPPLIER_TAX_ID not in result.stderr


def test_create_rejects_private_input_and_stale_evidence_then_records_the_current_purchase(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="protected asset create") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        payment = machine_purchase(tmp_path, acquired_on=_ACQUIRED_ON)
        revision = json.loads(machine_revision(_ASSET_ID, payment, in_service=_ACQUIRED_ON))
        descriptor = {
            "name": "Synthetic protected lathe",
            "serial_number": "synthetic-lathe-serial",
            "description": _PRIVATE_DESCRIPTION,
            "document_kind": "invoice",
            "document_number": "synthetic-acquisition-invoice",
            "supplier_name": "Synthetic protected supplier",
            "supplier_tax_id": _PRIVATE_SUPPLIER_TAX_ID,
        }
        valid = json.dumps({"revision": revision, "descriptor": descriptor})
        invalid_descriptor = {**descriptor, "document_kind": _PRIVATE_DESCRIPTION}
        for invalid in (
            "",
            f'{{"descriptor":"{_PRIVATE_DESCRIPTION}"',
            json.dumps({"revision": revision, "descriptor": invalid_descriptor}),
            valid.replace(f'"{_PRIVATE_DESCRIPTION}"', f'"{_PRIVATE_DESCRIPTION}", "description": "duplicate"'),
            valid + " " * 8192,
        ):
            refused = invoke_asset_create(invalid)
            assert refused.exit_code != 0, refused.output
            assert refused.stdout == ""
            assert require_error_document(refused.stderr)["error"]["code"] == "REFUSED_CLI_BOUNDARY"
            assert _PRIVATE_DESCRIPTION not in refused.stderr
            assert _PRIVATE_SUPPLIER_TAX_ID not in refused.stderr

        stale = {**revision, "acquisition": {**revision["acquisition"], "evidence_fingerprint": "f" * 64}}
        refused = invoke_asset_create(json.dumps({"revision": stale, "descriptor": descriptor}))
        assert refused.exit_code != 0, refused.output
        assert refused.stdout == ""
        error = require_error_document(refused.stderr)["error"]
        assert error["message"] == tr("ledger.actividad_asset.errors.acquisition_evidence_not_current")
        assert error["context"]["terminal_condition"] == "refused"
        assert error["context"]["effect"] == "none"
        for value in (payment, "f" * 64, _PRIVATE_DESCRIPTION, _PRIVATE_SUPPLIER_TAX_ID):
            assert value not in refused.stderr

        high_cost = "23456.78"
        excessive = {**revision, "basis": {**revision["basis"], "basis_amount": high_cost}}
        refused = invoke_asset_create(json.dumps({"revision": excessive, "descriptor": descriptor}))
        assert refused.exit_code != 0, refused.output
        error = require_error_document(refused.stderr)["error"]
        assert error["context"]["terminal_condition"] == "refused"
        assert error["context"]["cost"] == "[redacted]"
        assert high_cost not in refused.stderr
        assert _json(["app", "ledger", "actividad-asset", "list"])["rows"] == []

        created = invoke_asset_create(valid)
        assert created.exit_code == 0, created.output
        history = unwrap_schema_envelope(created.stdout)
        assert (
            history["revisions"][0]["acquisition"]["evidence_fingerprint"]
            == revision["acquisition"]["evidence_fingerprint"]
        )
        assert history["descriptors"][0]["facts"]["description"] == _PRIVATE_DESCRIPTION
        stored = ActividadAssetHistoryRepository(objects=profile.repository).load()
        assert stored.descriptors[0].facts.model_dump(mode="json") == descriptor
        assert _PRIVATE_DESCRIPTION not in created.stderr
        assert _PRIVATE_SUPPLIER_TAX_ID not in created.stderr
        assert _PRIVATE_DESCRIPTION not in caplog.text
        assert _PRIVATE_SUPPLIER_TAX_ID not in caplog.text
