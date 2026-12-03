"""A ledger split never cuts a payment an activity asset names as its acquisition.

``aeat app ledger split`` refuses such a payment with its own catalogue sentence,
which names the asset and leads to the asset's own form, and the payment stays
whole. An asset that already names a split payment, written before this guard,
shows a stale-acquisition finding in ``aeat app ledger actividad-asset list``.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from cadrumo.application.ledger.actions_split_merge import split_transaction
from cadrumo.application.ledger.models import SplitChildCommand
from cadrumo.core.errors.error_codes import ErrorCategory, get_error_exit_code
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.entrypoints.ledger_action_composition import compose_ledger_action_ports

from .actividad_asset_acquisition_support import MACHINE_PAID, cli_result, machine_purchase, machine_revision
from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_ASSET_ID = "torno-taller"
_NAME = "Torno del taller"
_YEAR = filing_year_envelope().horizon
_ACQUIRED_ON = date(_YEAR, 4, 5)
_HALF = MACHINE_PAID / 2


def _split_arguments(transaction_id: str) -> list[str]:
    return [
        *("app", "ledger", "split", transaction_id, "--yes"),
        *("--child-amount", str(_HALF), "--child-description", "Torno"),
        *("--child-amount", str(_HALF), "--child-description", "Fresa"),
    ]


def _stale_acquisitions() -> int:
    (row,) = cli_result(["app", "ledger", "actividad-asset", "list"])["rows"]
    return int(row["findings"]["stale_acquisition"])


def test_a_split_of_an_asset_acquisition_refuses_naming_the_asset(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="split guard") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        payment = machine_purchase(tmp_path, acquired_on=_ACQUIRED_ON)
        cli_result(
            [
                *("app", "ledger", "actividad-asset", "create", "--name", _NAME),
                machine_revision(_ASSET_ID, payment, in_service=_ACQUIRED_ON),
            ]
        )

        refused = invoke_cached_cli(["--format", "json", "--language", "es", *_split_arguments(payment)])
        assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
        error = json.loads(refused.output)["error"]
        assert error["code"] == "REFUSED_TRANSACTION_SPLIT_OWNED_BY_ASSET", error
        assert error["message"] == tr("errors.refused.transaction_split_owned_by_asset", locale="es", asset=_NAME), (
            error
        )
        assert _NAME in error["message"]

        assert _stale_acquisitions() == 0
        shown = cli_result(["app", "ledger", "view", payment])
        assert shown["transaction"]["lifecycle_state"] == "ACTIVE", shown


def test_an_asset_naming_an_already_split_payment_shows_a_stale_acquisition(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="split stale") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        payment = machine_purchase(tmp_path, acquired_on=_ACQUIRED_ON)
        cli_result(
            [
                *("app", "ledger", "actividad-asset", "create", "--name", _NAME),
                machine_revision(_ASSET_ID, payment, in_service=_ACQUIRED_ON),
            ]
        )
        assert _stale_acquisitions() == 0

        # A register written before the guard: the payment was split while the asset kept naming it.
        with bundled_indexed_authority().operation() as operation:
            split_transaction(
                bucket_id=profile.bucket_id,
                transaction_id=payment,
                children=(
                    SplitChildCommand(amount=_HALF, description="Torno"),
                    SplitChildCommand(amount=_HALF, description="Fresa"),
                ),
                actor="operator",
                ports=compose_ledger_action_ports(bucket_id=profile.bucket_id, operation=operation),
                released_asset_id=_ASSET_ID,
            )

        assert _stale_acquisitions() == 1
