"""Reconcile import through the real CLI: what it refuses, and what it says when it cannot compare."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cadrumo.adapters.inbound.justificante.parser import parse_justificante
from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from cadrumo.tests.cli_envelope import unwrap_envelope_notices, unwrap_schema_envelope
from cadrumo.tests.inventory import FIXTURES_DIR
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from ...native_profile_facts import native_general_iva_facts
from .cli_runner import invoke_cached_cli

__all__ = ["isolated_cli_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

#: A synthetic Modelo 130 receipt; its taxpayer is the profile registered below.
_RECEIPT = FIXTURES_DIR / "justificantes" / "modelo_130_2026Q1.pdf"


def _receipt_year() -> str:
    """The exercise the receipt states, so the work unit is addressed by the receipt's own coordinates."""
    ejercicio = parse_justificante(_RECEIPT).ejercicio
    assert ejercicio is not None
    return ejercicio


def _create_profile(tax_id: str) -> None:
    register_cli_profile(
        label="operator",
        facts={
            **native_general_iva_facts(),
            "identity.tax_id": tax_id,
            "identity.name": "Daniel",
            "identity.surnames": "Persona",
            "activities.description": "consultoria",
            "censo.activity_start_date": f"{_receipt_year()}-01-01",
            "taxpayer_type.irpf_income_categories": "actividad_economica",
            "irpf.estimation_regime": "directa_simplificada",
            "taxpayer_type.fiscal_residency": "resident_irpf",
            "tax_residence.ccaa": "madrid",
        },
        log_in=False,
    )


def _create_work(modelo: str) -> str:
    created = invoke_cached_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", modelo, "--year", _receipt_year(), "--period", "1T",
        ],
    )  # fmt: skip
    assert created.exit_code == 0, created.output
    work_unit_id = unwrap_schema_envelope(created.output)["work_unit_id"]
    assert isinstance(work_unit_id, str)
    return work_unit_id


def _import(work_unit_id: str, source: Path, *extra: str):
    return invoke_cached_cli(
        [
            "--format", "json", "--language", "en",
            "app", "modelo", "reconcile", "import", work_unit_id, "--file", str(source), *extra,
        ],
    )  # fmt: skip


def test_a_matching_receipt_with_nothing_calculated_is_refused_and_opens_the_calculation() -> None:
    """A ``matches`` with nothing compared would be false reassurance, so the import is refused."""
    _create_profile(parse_justificante(_RECEIPT).tax_id)
    work_unit_id = _create_work("130")

    imported = _import(work_unit_id, _RECEIPT)

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_CALCULATION_MISSING", imported.output
    # The settled refusal names the missing calculation and the command that supplies it.
    assert "no saved calculation" in error["message"], imported.output
    assert "aeat app modelo work calculate" in error["message"], imported.output
    history = invoke_cached_cli(["--format", "json", "app", "modelo", "reconcile", "list"])
    assert history.exit_code == 0, history.output
    assert unwrap_schema_envelope(history.output)["reconciliation_count"] == 0


def test_a_receipt_for_another_modelo_still_reports_the_mismatch_and_says_totals_were_not_compared() -> None:
    """An identity disagreement is a real result; the uncompared totals are told in catalogue words."""
    _create_profile(parse_justificante(_RECEIPT).tax_id)
    work_unit_id = _create_work("303")

    imported = _import(work_unit_id, _RECEIPT)

    assert imported.exit_code == 0, imported.output
    assert unwrap_schema_envelope(imported.output)["verdict"] == "mismatches"
    notices = unwrap_envelope_notices(imported.output)
    totals = [notice for notice in notices if notice["code"] == "totals_not_reconciled"]
    assert totals, imported.output
    assert "verdict reflects receipt identity only" not in totals[0]["message"], totals
    assert "303" in totals[0]["message"]


def test_an_unreadable_receipt_names_the_kind_option_and_its_values(tmp_path: Path) -> None:
    """The refusal names ``--kind`` and both evidence kinds it accepts."""
    _create_profile(parse_justificante(_RECEIPT).tax_id)
    work_unit_id = _create_work("130")
    not_a_receipt = tmp_path / "declaracion.pdf"
    not_a_receipt.write_bytes(text_pdf_bytes(("Modelo 303", "Autoliquidacion complementaria")))

    imported = _import(work_unit_id, not_a_receipt)

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_EVIDENCE_INVALID", imported.output
    # The hint names --kind with both values it accepts, so a filed declaration read as a receipt is recoverable.
    assert "--kind declaration" in error["message"], imported.output
    assert "--kind justificante" in error["message"], imported.output
