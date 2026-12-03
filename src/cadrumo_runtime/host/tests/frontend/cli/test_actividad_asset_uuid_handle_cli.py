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

from cadrumo.core.redaction.rules import CLI_PROFILE_ID_PLACEHOLDER
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.cli_envelope import unwrap_schema_envelope

from .actividad_asset_acquisition_support import machine_purchase, machine_revision
from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_LABEL = "uuid asset handle"
#: A synthetic version-4 UUID, as the desktop's asset form mints one.
_ASSET_ID = "5f0c2a4e-9b1d-4e7a-8c3f-2d6b7a1e9c04"
_YEAR = filing_year_envelope().horizon
_ACQUIRED_ON = date(_YEAR, 4, 5)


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
