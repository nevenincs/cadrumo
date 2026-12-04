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
from cadrumo.tests.pdf_fixtures import multi_page_text_pdf_bytes, text_pdf_bytes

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
    # The calculate door crosses the runtime with the refusal, bound to this work unit.
    door = error["action"]["action"]
    assert door is not None, imported.output
    assert door["action_id"] == "operator.modelo.work.calculate", imported.output
    assert work_unit_id in json.dumps(error["action"]["argument_bindings"]), imported.output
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
    # What could not be read is named in catalogue words, not by the parser's field id.
    assert "the secure verification code (CSV)" in error["message"], imported.output


def _declaration_with_blank_compensation_boxes(tax_id: str) -> bytes:
    """A synthetic four-page 303 declaration whose compensation boxes print no value.

    A blank box leaves only its own printed number on the line, so the reading
    falls below the profile's coverage and the import is refused.
    """
    return multi_page_text_pdf_bytes(
        (
            "Modelo 303 Autoliquidacion Impuesto sobre el Valor Anadido",
            f"Identificacion (1) NIF: {tax_id}",
            f"Devengo (2) Ejercicio {_receipt_year()} Periodo 1T",
            "Total cuota devengada (152 + 167 + 03) ........ 27 2.100,00",
            "Por cuotas soportadas en operaciones interiores corrientes ........ 28 5.000,00 29 1.050,00",
            "En adquisiciones intracomunitarias de bienes y servicios corrientes ........ 36 37",
            "Total a deducir (29 + 31 + 33) ........ 45 1.050,00",
            "Resultado regimen general (27 - 45) ........ 46 1.050,00",
        ),
        (
            "Suma de resultados (46 + 58 + 76) ........ 64 1.050,00",
            "Atribuible a la Administracion del Estado ........ 66 1.050,00",
            "Cuotas a compensar pendientes de periodos anteriores ........ 110",
            "Cuotas a compensar de periodos anteriores aplicadas en este periodo ........ 78",
            "Cuotas a compensar de periodos previos pendientes para periodos posteriores (110 - 78) ........ 87",
            "Resultado de la autoliquidacion (66 + 77 - 78 + 68 + 108) ........ 69 1.050,00",
            "Resultado (69 - 70 + 109) ........ 71 1.050,00",
        ),
        ("Ingreso (7) Importe: I 1.050,00",),
        ("Codigo Seguro de Verificacion: SANITIZED",),
    )


def test_a_declaration_with_unreadable_boxes_names_each_box_by_its_printed_number(tmp_path: Path) -> None:
    """The refusal tells which boxes could not be read, by the numbers the form prints, never internal ids."""
    tax_id = parse_justificante(_RECEIPT).tax_id
    _create_profile(tax_id)
    work_unit_id = _create_work("303")
    declaration = tmp_path / "declaracion.pdf"
    declaration.write_bytes(_declaration_with_blank_compensation_boxes(tax_id))

    imported = _import(work_unit_id, declaration, "--kind", "declaration")

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_EVIDENCE_INVALID", imported.output
    message = error["message"]
    for box in ("37", "110", "78", "87"):
        assert f"box {box}" in message, imported.output
    assert "iva.compensacion" not in imported.output, imported.output
    assert "--kind justificante" in message, imported.output
    assert "--kind declaration" not in message, imported.output
    assert "Rectifying declarations are not supported yet" in message, imported.output


def test_a_selected_rectification_refuses_without_a_circular_kind_hint(tmp_path: Path) -> None:
    _create_profile(parse_justificante(_RECEIPT).tax_id)
    work_unit_id = _create_work("303")
    declaration = tmp_path / "rectificativa.pdf"
    declaration.write_bytes(text_pdf_bytes(("Modelo 303", "Autoliquidacion rectificativa X")))

    imported = _import(work_unit_id, declaration, "--kind", "declaration")

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_EVIDENCE_INVALID", imported.output
    assert "Rectifying declarations are not supported yet" in error["message"], imported.output
    assert "--kind declaration" not in error["message"], imported.output
