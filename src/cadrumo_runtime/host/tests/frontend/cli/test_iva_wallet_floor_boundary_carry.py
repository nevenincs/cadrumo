"""The first supported year's first 303 takes the carry stated for the quarter just before the floor.

LIVA art. 99.Cinco lets a 303 credit (casilla 72) be compensated in the
returns of the next four years, so the floor year's first quarter can open
with a credit from the last quarter below the floor. That quarter lies outside
the support envelope: no edition is selected for it and nothing is calculated
there, but the person may state its carry through the wallet seed, and the floor
year's 1T then reaches it through the same override door an in-envelope seed
serves. Every year here is written from the published envelope.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from click.testing import Result

from cadrumo.domain.calculations.registry.iva_wallet_carry_targets import MODELO_303_IVA_COMPENSATION_BINDING_ID
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from .cli_runner import invoke_cached_cli
from .iva_wallet_inspector_support import seed_full_autonomo_profile_for_guidance
from .runtime_profile_backend import runtime_cli_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_ENGLISH = {"CADRUMO_OUTPUT_LANGUAGE": "en"}
_SEEDED = "150.00"
_BASE = "1000.00"
_CUOTA = "210.00"
#: The printed box number of each figure checked, and the casilla id it is held under.
_BOXES = {
    "27": "27",
    "110": "iva.compensacion-pendiente-periodos-anteriores",
    "78": "iva.compensacion-aplicada-periodo",
    "87": "iva.compensacion-pendiente-periodos-posteriores",
    "71": "71",
}


def _envelope_payload(result: Result) -> dict[str, object]:
    """The JSON envelope the command printed, ahead of any diagnostic line after it."""
    start = result.output.index("{")
    payload, _end = json.JSONDecoder().raw_decode(result.output[start:])
    assert isinstance(payload, dict)
    return cast("dict[str, object]", payload)


def _result_payload(result: Result) -> dict[str, object]:
    """The ``result`` member of the command's JSON envelope."""
    payload = _envelope_payload(result)["result"]
    assert isinstance(payload, dict)
    return cast("dict[str, object]", payload)


def _seed(filing_year: int, period: str, *, output_format: str = "text") -> Result:
    return invoke_cached_cli(
        [
            "--format", output_format,
            "app", "modelo", "iva-wallet", "seed",
            "--filing-year", str(filing_year),
            "--period", period,
            "--amount", _SEEDED,
            "--confirm",
        ],
        env=_ENGLISH,
    )  # fmt: skip


def _calculate(floor: int, *answer: str) -> Result:
    return invoke_cached_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "calculate",
            "--modelo", "303", "--year", str(floor), "--period", "1T",
            *answer,
        ],
        env=_ENGLISH,
    )  # fmt: skip


def _attest(work_unit_id: str, amount: str) -> Result:
    return invoke_cached_cli(
        [
            "app", "modelo", "work", "attest-prior-value", work_unit_id,
            "modelo-303-compensacion-pendiente-anteriores", amount, "--yes",
        ],
        env=_ENGLISH,
    )  # fmt: skip


def _readiness(filing_year: int, period: str) -> dict[str, object]:
    result = invoke_cached_cli(
        [
            "--format", "json",
            "app", "modelo", "readiness",
            "--modelo", "303", "--year", str(filing_year), "--period", period,
        ],
        env=_ENGLISH,
    )  # fmt: skip
    assert result.exit_code in {0, 2}, result.output
    return _result_payload(result)


def _missing_binding_ids(readiness: dict[str, object]) -> set[str]:
    missing = readiness["missing_bindings"]
    assert isinstance(missing, list)
    return {binding["binding_id"] for binding in missing}


@pytest.mark.parametrize("amount", ("0.00", _SEEDED))
def test_readiness_uses_the_saved_opening_balance_before_work_exists(tmp_path: Path, amount: str) -> None:
    floor = filing_year_envelope().floor
    with runtime_cli_profile(tmp_path=tmp_path) as profile:
        seed_full_autonomo_profile_for_guidance(profile.bucket_id, activity_start=date(floor - 2, 1, 1))
        pending = _readiness(floor, "1T")
        seeded = invoke_cached_cli(
            [
                "app", "modelo", "iva-wallet", "seed",
                "--filing-year", str(floor - 1), "--period", "4T", "--amount", amount, "--confirm",
            ],
            env=_ENGLISH,
        )  # fmt: skip
        assert seeded.exit_code == 0, seeded.output
        if amount != "0.00":
            assert MODELO_303_IVA_COMPENSATION_BINDING_ID in _missing_binding_ids(_readiness(floor, "1T"))
            override = invoke_cached_cli(
                [
                    "app", "modelo", "iva-wallet", "override", "--filing-year", str(floor), "--period", "1T",
                    "--amount", amount, "--reason", "Confirm synthetic opening credit",
                    "--evidence-locator", "operator-note:synthetic-opening-credit", "--confirm",
                ],
                env=_ENGLISH,
            )  # fmt: skip
            assert override.exit_code == 0, override.output
        resolved = _readiness(floor, "1T")

    assert pending["profile_ready"] is True
    assert pending["binding_ready"] is False
    pending_bindings = _missing_binding_ids(pending)
    assert MODELO_303_IVA_COMPENSATION_BINDING_ID in pending_bindings
    assert _missing_binding_ids(resolved) == pending_bindings - {MODELO_303_IVA_COMPENSATION_BINDING_ID}


def test_readiness_lists_only_the_movement_still_waiting_for_classification(tmp_path: Path) -> None:
    floor = filing_year_envelope().floor
    with runtime_cli_profile(tmp_path=tmp_path) as profile:
        seed_full_autonomo_profile_for_guidance(profile.bucket_id)
        transaction_ids = []
        for day in (1, 2):
            added = invoke_cached_cli(
                [
                    "--format", "json", "app", "ledger", "add",
                    "--date", date(floor, 2, day).isoformat(), "--amount", "20.00",
                    "--direction", "OUTGOING", "--description", "Synthetic movement",
                ],
                env=_ENGLISH,
            )  # fmt: skip
            assert added.exit_code == 0, added.output
            transaction_id = _result_payload(added)["transaction_id"]
            assert isinstance(transaction_id, str)
            transaction_ids.append(transaction_id)
        excluded = invoke_cached_cli(
            ["app", "ledger", "exclude", transaction_ids[0], "--reason", "Personal movement", "--yes"],
            env=_ENGLISH,
        )
        assert excluded.exit_code == 0, excluded.output
        readiness = _readiness(floor, "1T")

    issues = readiness["ledger_issues"]
    assert isinstance(issues, list)
    assert [(issue["transaction_id"], issue["reason"]) for issue in issues] == [
        (transaction_ids[1], "missing_business_classification")
    ]
    assert readiness["ledger_ready"] is False
    assert MODELO_303_IVA_COMPENSATION_BINDING_ID not in _missing_binding_ids(readiness)


def test_the_app_overview_lists_every_command_the_modelo_group_mounts() -> None:
    group = invoke_cached_cli(["app", "modelo", "--help"], env=_ENGLISH)
    overview = invoke_cached_cli(["app", "--help"], env=_ENGLISH)

    assert group.exit_code == 0, group.output
    assert overview.exit_code == 0, overview.output
    listed = group.output.split("Commands:", 1)[1].splitlines()
    mounted = {match.group(1) for line in listed if (match := re.match(r"^  (\S+)\s", line)) is not None}
    assert "iva-wallet" in mounted
    for name in sorted(mounted):
        assert f"aeat app modelo {name} " in overview.output, name


def test_the_floor_years_first_303_takes_the_carry_stated_for_the_quarter_before_the_floor(tmp_path: Path) -> None:
    floor = filing_year_envelope().floor
    with runtime_cli_profile(tmp_path=tmp_path) as profile:
        seed_full_autonomo_profile_for_guidance(profile.bucket_id, activity_start=date(floor - 2, 1, 1))

        # Only the last quarter just below the floor carries into the floor year; any earlier
        # quarter stays outside the envelope, and its refusal names no empty list of revisions.
        for filing_year, period in ((floor - 1, "3T"), (floor - 2, "4T")):
            refused = _seed(filing_year, period)
            assert refused.exit_code != 0, refused.output
            assert str(filing_year) in refused.output
            assert "revisions covering that coordinate" not in refused.output

        seeded = _seed(floor - 1, "4T", output_format="json")
        assert seeded.exit_code == 0, seeded.output
        seed_payload = _result_payload(seeded)
        assert seed_payload["provenance"] == "operator_seed"

        sale = invoke_cached_cli(
            [
                "app", "ledger", "add",
                "--date", date(floor, 2, 15).isoformat(),
                "--amount", "1210.00",
                "--direction", "INCOMING",
                "--description", "Factura consultoria primer trimestre",
                "--counterparty", "Cliente SA",
                "--classification", "BUSINESS",
                "--taxable-base", _BASE,
                "--iva-rate", "0.21",
                "--iva-amount", _CUOTA,
                "--irpf-category", "actividad_economica",
            ]
        )  # fmt: skip
        assert sale.exit_code == 0, sale.output

        created = invoke_cached_cli(
            [
                "--format",
                "json",
                "app",
                "modelo",
                "work",
                "create",
                "--modelo",
                "303",
                "--year",
                str(floor),
                "--period",
                "1T",
            ]
        )
        assert created.exit_code == 0, created.output

        # The joint-return answer is never presumed, and the refusal names the flags that give it.
        unanswered = invoke_cached_cli(
            ["app", "modelo", "work", "calculate", "--modelo", "303", "--year", str(floor), "--period", "1T"],
            env=_ENGLISH,
        )
        assert unanswered.exit_code != 0, unanswered.output
        assert "--joint-return-elected" in unanswered.output
        assert "--no-joint-return-elected" in unanswered.output

        # A stated carry with no AEAT wallet behind it is applied only through the override,
        # which the refusal serves with the stated amount and the target quarter bound.
        blocked = _calculate(floor, "--no-joint-return-elected")
        assert blocked.exit_code != 0, blocked.output
        refusal = json.dumps(_envelope_payload(blocked))
        assert "local_recurrence_requires_override" in refusal
        assert "operator.modelo.iva_wallet.override" in refusal
        assert _SEEDED in refusal

        override = invoke_cached_cli(
            [
                "--format", "json",
                "app", "modelo", "iva-wallet", "override",
                "--filing-year", str(floor),
                "--period", "1T",
                "--amount", _SEEDED,
                "--reason", "Crédito a compensar del último trimestre anterior",
                "--evidence-locator", "Modelo 303 4T presentado",
                "--confirm",
            ]
        )  # fmt: skip
        assert override.exit_code == 0, override.output

        calculated = _calculate(floor, "--no-joint-return-elected")
        assert calculated.exit_code == 0, calculated.output
        values = _result_payload(calculated)["casilla_values"]
        assert isinstance(values, dict)
        work_unit_id = _result_payload(created)["work_unit_id"]
        assert isinstance(work_unit_id, str)

        # One stated figure per quarter: the same figure stated on the declaration changes nothing,
        # a different one is refused with the override door, and stating it after replacing the
        # override through that door is accepted.
        same = _attest(work_unit_id, _SEEDED)
        assert same.exit_code == 0, same.output
        differing = _attest(work_unit_id, "100.00")
        assert differing.exit_code != 0, differing.output
        assert "iva-wallet override" in differing.output
        assert "iva-wallet balance" in differing.output
        replaced = invoke_cached_cli(
            [
                "app", "modelo", "iva-wallet", "override",
                "--filing-year", str(floor),
                "--period", "1T",
                "--amount", "100.00",
                "--reason", "Cifra corregida del crédito a compensar",
                "--evidence-locator", "Modelo 303 4T presentado, rectificado",
                "--confirm",
            ]
        )  # fmt: skip
        assert replaced.exit_code == 0, replaced.output
        restated = _attest(work_unit_id, "100.00")
        assert restated.exit_code == 0, restated.output

    # By hand: the sale's cuota devengada [27] is 210.00 with nothing deducted; the 150.00
    # pending from the earlier quarter [110] is applied in full [78], leaving nothing [87],
    # so the quarter's result [71] is 210.00 - 150.00 = 60.00. Boxes 110, 78 and 87 are
    # held under their registry ids.
    figures = {box: Decimal(str(values[box])) for box in _BOXES.values()}
    assert figures == {
        _BOXES["27"]: Decimal("210.00"),
        _BOXES["110"]: Decimal("150.00"),
        _BOXES["78"]: Decimal("150.00"),
        _BOXES["87"]: Decimal("0.00"),
        _BOXES["71"]: Decimal("60.00"),
    }
