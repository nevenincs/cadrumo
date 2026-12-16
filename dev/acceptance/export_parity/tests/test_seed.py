"""The seed's carry lane decides which prior-year facts it brings in, and brings each in once.

The installed CLI is replaced by a recorder here: these tests pin the seed's own
sequencing, not the product's answer to it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, override

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from dev.acceptance.installed_cli import InstalledCli

from ..scenario import scenario_assets, scenario_years
from ..seed import carried_years
from ..seed_campaign import Seeder
from ..seed_contracts import SeedReceipt

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_ALL_STAGES = ("ledger", "amortization", "withholding", "modelos")


def _years(operation: PinnedAuthorityOperation) -> tuple[int, int]:
    years = scenario_years(authority=operation)
    return years[-2], years[-1]


class _RecordingCli(InstalledCli):
    """Answers every command with success and keeps the argv it was given."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.stdin_payloads: list[str | None] = []

    @override
    def run(
        self,
        args: Sequence[str],
        *,
        authenticated: bool = True,
        allow_error: bool = False,
        stdin_payload: str | None = None,
        command: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(tuple(args))
        self.stdin_payloads.append(stdin_payload)
        return {"status": "success", "result": {"provenance": "operator_seed"}}


def _seeder(cli: InstalledCli, tmp_path: Path, operation: PinnedAuthorityOperation) -> Seeder:
    receipt_path = tmp_path / "seed-receipt.json"
    receipt = SeedReceipt.load(receipt_path) or SeedReceipt(
        scenario="test", authority_generation="test", executable_sha256="test", carry_evidence="synthetic_csv_register"
    )
    return Seeder(
        cli,
        receipt=receipt,
        receipt_path=receipt_path,
        artifact_dir=tmp_path / "evidence",
        first_year=_years(operation)[1],
    )


def test_the_honest_lane_carries_no_prior_year_evidence(operation: PinnedAuthorityOperation) -> None:
    _prior_year, seeded_year = _years(operation)
    assert carried_years((seeded_year,), stages=_ALL_STAGES, carry_evidence="none") == ()


def test_the_synthetic_lane_carries_only_into_a_year_whose_predecessor_is_not_seeded(
    operation: PinnedAuthorityOperation,
) -> None:
    prior_year, seeded_year = _years(operation)
    assert carried_years((seeded_year,), stages=_ALL_STAGES, carry_evidence="synthetic_csv_register") == (seeded_year,)
    assert carried_years((prior_year, seeded_year), stages=_ALL_STAGES, carry_evidence="synthetic_csv_register") == (
        prior_year,
    )
    assert carried_years((seeded_year,), stages=("ledger",), carry_evidence="synthetic_csv_register") == ()


def test_the_prior_fourth_quarter_compensation_is_declared_as_a_proven_zero(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    # The prior year's 4T is 879.90 a ingresar, so it leaves nothing to compensate: 0.00, not an absent value.
    prior_year, seeded_year = _years(operation)
    cli = _RecordingCli()

    _seeder(cli, tmp_path, operation).carry_m303_compensation(seeded_year, authority=operation)

    assert cli.calls == [
        (
            "app",
            "modelo",
            "iva-wallet",
            "seed",
            "--filing-year",
            str(prior_year),
            "--period",
            "4T",
            "--amount",
            "0.00",
            "--confirm",
        )
    ]


def test_a_resumed_seed_does_not_declare_the_opening_balance_twice(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _prior_year, seeded_year = _years(operation)
    first, resumed = _RecordingCli(), _RecordingCli()
    _seeder(first, tmp_path, operation).carry_m303_compensation(seeded_year, authority=operation)

    _seeder(resumed, tmp_path, operation).carry_m303_compensation(seeded_year, authority=operation)

    assert len(first.calls) == 1
    assert resumed.calls == []


class _LedgerCli(_RecordingCli):
    """Answers like a fresh store: each add mints an identity, and the register offers each payment's held invoice."""

    def __init__(self) -> None:
        super().__init__()
        self.held: dict[str, str] = {}

    @override
    def run(
        self,
        args: Sequence[str],
        *,
        authenticated: bool = True,
        allow_error: bool = False,
        stdin_payload: str | None = None,
        command: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(tuple(args))
        self.stdin_payloads.append(stdin_payload)
        minted = f"{len(self.calls):064x}"
        if tuple(args[:3]) == ("app", "ledger", "add"):
            if "--purchase-invoice-evidence-id" in args:
                self.held[minted] = args[list(args).index("--purchase-invoice-evidence-id") + 1]
            return {"status": "success", "result": {"transaction_id": minted}}
        if tuple(args[:4]) == ("app", "ledger", "actividad-asset", "acquisition-candidates"):
            candidates = [
                {"transaction_id": tx, "invoice_evidence_id": evidence, "evidence_fingerprint": f"d{evidence[-63:]}"}
                for tx, evidence in self.held.items()
            ]
            return {"status": "success", "result": {"candidates": candidates}}
        return {
            "status": "success",
            "result": {"evidence_id": f"evidence-{minted}", "invoice_id": minted, "rows": [], "claim": {}},
        }


def test_every_registered_asset_names_the_invoice_its_payment_holds_and_the_registers_digest(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _prior_year, seeded_year = _years(operation)
    cli = _LedgerCli()

    _seeder(cli, tmp_path, operation).ledger(seeded_year, authority=operation)

    documents = [
        json.loads(str(payload))
        for call, payload in zip(cli.calls, cli.stdin_payloads, strict=True)
        if call == ("app", "ledger", "actividad-asset", "create", "--asset-stdin")
    ]
    assert all(document["descriptor"] == {"name": "Parity element"} for document in documents)
    created = [document["revision"] for document in documents]
    registered = {
        asset.asset_id for asset in scenario_assets(authority=operation) if asset.in_service.year <= seeded_year
    }
    assert {revision["asset_id"] for revision in created} == registered
    for revision in created:
        lineage = revision["acquisition"]
        evidence_id = cli.held[lineage["observed_transaction_id"]]
        assert lineage == {
            "observed_transaction_id": lineage["observed_transaction_id"],
            "invoice_evidence_id": evidence_id,
            "evidence_fingerprint": f"d{evidence_id[-63:]}",
        }
