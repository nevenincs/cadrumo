"""The CLI export receipt names the account its fichero carries, never the account itself.

A domiciliación or devolución fichero carries an own account, and the
``MODELO_EXPORTED`` event records which one by role and opaque own-account id.
The ``--json`` receipt projects that same reference so it can be joined to its
event, and never any account digits. An ingreso carries no account page and the
receipt leaves the field out.

Real encrypted persistence, published authority, calculation, verification and
CLI export are used.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cadrumo.core.time.clock import frozen_clock
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.transactions.own_accounts import OwnAccountRole
from cadrumo.entrypoints.tests.profile_persistence.export_output_paths_support import (
    own_account,
    register_own_account,
)
from cadrumo.entrypoints.tests.profile_persistence.modelo_303_export_support import (
    M303_SUPPORT_VERIFIED_AT,
    build_verified_modelo_303_revision,
)
from cadrumo.tests.cli_envelope import require_schema_envelope
from cadrumo_runtime.host.tests.frontend.cli.cli_runner import invoke_cached_cli

from .runtime_profile_backend import runtime_cli_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

#: The 303 fixture replays May; see ``test_export_m303_printed_total``.
_MAY_REPLAY_PROFILE = "may-replay"
#: The export runs on the fixture's own timeline, just after its verification.
_EXPORTED_AT = M303_SUPPORT_VERIFIED_AT + timedelta(minutes=1)

#: A synthetic Spanish IBAN with a valid checksum.
_CHARGE_IBAN = "ES9121000418450200051332"
#: The account number inside it: no receipt may carry it, with or without the country prefix.
_ACCOUNT_DIGITS = _CHARGE_IBAN[4:]


def _export_json(revision_id: str, output: Path, *options: str) -> dict[str, Any]:
    exported = invoke_cached_cli(
        ["--format", "json", "app", "modelo", "export", "--revision", revision_id, "--output", str(output), *options],
    )
    assert exported.exit_code == 0, exported.output
    assert _ACCOUNT_DIGITS not in exported.output
    return require_schema_envelope(exported.output)


def test_a_domiciliacion_receipt_names_the_charge_account_its_event_records(tmp_path: Path) -> None:
    with (
        frozen_clock(_EXPORTED_AT),
        runtime_cli_profile(tmp_path=tmp_path, label=_MAY_REPLAY_PROFILE),
        bundled_indexed_authority().operation() as operation,
    ):
        _nif, bucket_id, revision, _work, _calc, event_repo = build_verified_modelo_303_revision(
            positive_result=True,
            operation=operation,
        )
        account_id = register_own_account(
            bucket_id, own_account("Cargo", _CHARGE_IBAN), designate=(OwnAccountRole.CHARGE,)
        )
        output = tmp_path / "303-domiciliacion.txt"
        result = _export_json(revision.calculation_revision_id, output, "--payment-election", "domiciliacion")
        event = event_repo.load().for_bucket(bucket_id, event_types=(BucketEventType.MODELO_EXPORTED,))[-1]

    assert result["payment_election"] == "domiciliacion", result
    assert result["selected_account"] == {"role": "charge", "own_account_id": account_id}
    assert result["bucket_event_id"] == event.event_id
    assert event.payload["selected_account_role"] == "charge"
    assert event.payload["selected_own_account_id"] == account_id
    # The fichero itself does carry the account; only the receipt must not.
    assert _CHARGE_IBAN in output.read_bytes().decode("latin-1")


def test_a_receipt_without_an_account_page_carries_no_account(tmp_path: Path) -> None:
    with (
        frozen_clock(_EXPORTED_AT),
        runtime_cli_profile(tmp_path=tmp_path, label=_MAY_REPLAY_PROFILE),
        bundled_indexed_authority().operation() as operation,
    ):
        _nif, _bucket_id, revision, *_repositories = build_verified_modelo_303_revision(
            positive_result=True,
            operation=operation,
        )
        result = _export_json(revision.calculation_revision_id, tmp_path / "303-ingreso.txt")

    assert result["resolved_result_disposition"] == "I", result
    assert "selected_account" not in result
