"""Real CLI journey: the four filed Modelo 303 ficheros, imported over changed quarters, feed the Modelo 390.

The operator books each quarter's sale, calculates, verifies and exports the
quarter's Modelo 303: that fichero is what was filed. A sale booked afterwards
in the same quarter changes the local calculation. Bringing the filed fichero
back with ``filing-record import --file`` records the filed return, whose
figures stay in force over the later local ones, and the annual Modelo 390
folds the filed figures (Orden EHA/3111/2009: the resumen anual reconciles the
quarterly autoliquidaciones as filed).

A casilla spreadsheet cannot stand in for a Modelo 303 fichero: the filed 303
observation needs the tipo de declaración, which only the fichero states, so
the spreadsheet is refused naming the import door again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import open_test_profile_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_cli_backend
from cadrumo.application.user_profile.tests.persona_profile_facts import directa_normal_tax_id
from cadrumo.core.bucket_pointer import resolve_active_bucket_id
from cadrumo.core.period import Period
from cadrumo.core.time.clock import today_madrid
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import (
    published_snapshot,
    published_supported_filing_years,
)
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)
from cadrumo.entrypoints.cli.tests.cli_fixture_worlds import invoke_filing_import
from cadrumo.entrypoints.cli.tests.ordinary_m303_scenarios import joint_return_options
from cadrumo.tests.cli_envelope import require_error_document, unwrap_schema_envelope

from .cli_runner import invoke_cached_cli
from .modelo_profile_seed import ProfileSeeder, seed_profile
from .test_m303_zero_cuota_and_investment_inputs_cli import profile_facts

__all__ = ["isolated_cli_backend", "seed_profile"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_QUARTERS = ("1T", "2T", "3T", "4T")
_QUARTER_MONTH = {"1T": 2, "2T": 5, "3T": 8, "4T": 11}
_SALE_BASE = Decimal("10000.00")
_SALE_CUOTA = Decimal("2100.00")
_LATE_BASE = Decimal("100.00")
_LATE_CUOTA = Decimal("21.00")
_M390_DEVENGADA = "iva.anual.reconciliacion.devengada-303"


def _filing_year() -> int:
    """The latest supported exercise whose four quarters have all ended, read from the registry envelope."""
    supported = published_supported_filing_years()
    assert supported is not None
    return max(year for year in supported.years if year < today_madrid().year)


def _invoke(args: list[str]) -> Result:
    return invoke_cached_cli(["--format", "json", *args])


def _ok(result: Result) -> dict[str, Any]:
    assert result.exit_code == 0, result.output
    return unwrap_schema_envelope(result.output)


def _save_wallet_decisions(year: int) -> None:
    """A neutral, AEAT-validated nil compensation for each quarter, read from a wallet captured today."""
    bucket_id = resolve_active_bucket_id()
    assert bucket_id is not None
    decided_at = datetime.now(UTC)
    with (
        open_test_profile_session(bucket_id),
        bundled_indexed_authority().operation() as operation,
    ):
        repository = IvaWalletDecisionRepository(operation=operation)
        for period in _QUARTERS:
            repository.save_decision(
                IvaCompensationReconciliationDecision(
                    taxpayer_nif=directa_normal_tax_id(),
                    target_year=year,
                    target_period=Period.from_year_and_code(year, period),
                    target_registry_snapshot_ref=published_snapshot(
                        "303", filing_year=year, period=period
                    ).snapshot_ref,
                    source_registry_snapshot_refs=(),
                    selected_authority="aeat_wallet",
                    selected_amount=Decimal("0.00"),
                    wallet_amount=Decimal("0.00"),
                    local_recurrence_amount=None,
                    override_amount=None,
                    divergence="match",
                    blocked=False,
                    stale_wallet=False,
                    reason_identity="aeat_wallet_validated",
                    wallet_captured_at=decided_at,
                    authority_sources=(
                        IvaCompensationAuthoritySource(
                            source_kind="aeat_wallet",
                            amount=Decimal("0.00"),
                            source_locator=f"test://wallet/{year}/{period}",
                            captured_at=decided_at,
                            registry_snapshot_refs=(),
                        ),
                    ),
                    decided_at=decided_at,
                )
            )


def _add_sale(year: int, period: str, *, day: int, base: Decimal, cuota: Decimal, label: str) -> None:
    _ok(
        _invoke(
            [
                "app", "ledger", "add",
                "--date", f"{year}-{_QUARTER_MONTH[period]:02d}-{day:02d}",
                "--amount", str(base + cuota),
                "--direction", "INCOMING",
                "--description", f"Factura {label} {period}",
                "--counterparty", "Cliente SA",
                "--classification", "BUSINESS",
                "--taxable-base", str(base),
                "--iva-rate", "0.21",
                "--iva-amount", str(cuota),
                "--irpf-category", "actividad_economica",
            ]
        )
    )  # fmt: skip


def _calculate(work_unit_id: str, year: int, period: str) -> dict[str, Any]:
    answers = joint_return_options(joint_return_elected=False)
    calculated = _invoke(["app", "modelo", "work", "calculate", work_unit_id, *answers])
    if period == "4T" and calculated.exit_code != 0:
        # The last quarter asks whether the Modelo 390 is due; this filer files it.
        _ok(
            _invoke(
                [
                    *("app", "modelo", "work", "attest-m303-exonerado-390", "--year", str(year)),
                    *("--period", "4T", "--observed-at", datetime(year + 1, 1, 2, 12, tzinfo=UTC).isoformat()),
                ]
            )
        )
        calculated = _invoke(["app", "modelo", "work", "calculate", work_unit_id, *answers])
    return _ok(calculated)


def test_filed_303_ficheros_imported_over_changed_quarters_put_their_figures_into_the_390(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    seeded_profile = cast(ProfileSeeder, request.getfixturevalue(seed_profile.__name__))
    seeded_profile(label="operator", facts=profile_facts())
    year = _filing_year()
    _save_wallet_decisions(year)

    filed_devengada = Decimal("0")
    outcomes: list[object] = []
    for period in _QUARTERS:
        _add_sale(year, period, day=10, base=_SALE_BASE, cuota=_SALE_CUOTA, label="venta")
        created = _ok(
            _invoke(["app", "modelo", "work", "create", "--modelo", "303", "--year", str(year), "--period", period])
        )
        work_unit_id = str(created["work_unit_id"])
        filed = _calculate(work_unit_id, year, period)
        filed_values = cast(dict[str, object], filed["casilla_values"])
        filed_devengada += Decimal(str(filed_values["27"]))
        revision_id = str(filed["calculation_revision_id"])
        verified = _ok(_invoke(["app", "modelo", "work", "verify", revision_id]))
        assert verified["granted_verificado_completo"] is True, verified
        fichero = tmp_path / f"modelo-303-{period}.txt"
        _ok(_invoke(["app", "modelo", "export", "--revision", revision_id, "--output", str(fichero)]))

        _add_sale(year, period, day=20, base=_LATE_BASE, cuota=_LATE_CUOTA, label="tardia")
        local = _calculate(work_unit_id, year, period)
        local_values = cast(dict[str, object], local["casilla_values"])
        assert Decimal(str(local_values["27"])) == Decimal(str(filed_values["27"])) + _LATE_CUOTA

        imported = _ok(
            invoke_filing_import(
                invoke_cached_cli,
                work_unit_id=work_unit_id,
                evidence_kind="aeat_csv_register",
                evidence_reference_id=f"CSVSINTETICO303{period}",
                options=("--file", str(fichero)),
            )
        )
        outcomes.append(cast(dict[str, object], imported["reconciliation"])["outcome"])

    created_annual = _ok(
        _invoke(["app", "modelo", "work", "create", "--modelo", "390", "--year", str(year), "--period", "0A"])
    )
    annual = _ok(_invoke(["app", "modelo", "work", "calculate", str(created_annual["work_unit_id"])]))

    assert outcomes == ["appended"] * len(_QUARTERS)
    annual_values = cast(dict[str, object], annual["casilla_values"])
    assert Decimal(str(annual_values[_M390_DEVENGADA])) == filed_devengada
    assert filed_devengada == len(_QUARTERS) * _SALE_CUOTA


def test_a_casilla_spreadsheet_for_a_303_is_refused_naming_the_fichero(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    seeded_profile = cast(ProfileSeeder, request.getfixturevalue(seed_profile.__name__))
    seeded_profile(label="operator", facts=profile_facts())
    year = _filing_year()
    created = _ok(
        _invoke(["app", "modelo", "work", "create", "--modelo", "303", "--year", str(year), "--period", "1T"])
    )
    spreadsheet = tmp_path / "casillas.csv"
    spreadsheet.write_text("casilla,valor\n27,2100.00\n", encoding="utf-8")

    refused = invoke_filing_import(
        invoke_cached_cli,
        work_unit_id=str(created["work_unit_id"]),
        evidence_kind="aeat_csv_register",
        evidence_reference_id="CSVSINTETICO3031T",
        options=("--file", str(spreadsheet)),
    )

    assert refused.exit_code != 0, refused.output
    error = require_error_document(refused.output)["error"]
    assert isinstance(error, dict)
    assert error["context"]["modelo"] == "303", error
    action = error["action"]
    assert isinstance(action, dict)
    assert action["action"]["action_id"] == "operator.modelo.filing_record.import", error
    bound = {item["argument_name"]: item for item in action["argument_bindings"]}
    assert bound["evidence_kind"]["value"] == "aeat_csv_register", action
    assert bound["evidence_kind"]["source"] == "operator_action.request_context", action
    assert "evidence_reference_id" not in bound
    assert "CSVSINTETICO3031T" not in refused.output
    assert bound["work_unit_id"]["value"] == created["work_unit_id"], action
