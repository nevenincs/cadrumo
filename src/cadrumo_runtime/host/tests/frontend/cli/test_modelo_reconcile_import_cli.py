"""Reconcile import through the real CLI: what it refuses, and what it says when it cannot compare."""

from __future__ import annotations

import json
from hashlib import sha256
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


_HELD_CSV = "SYNTHETIC130ZERO1"


def _held_receipt(tax_id: str, *, period: str = "1T", modelo: str = "130") -> bytes:
    return multi_page_text_pdf_bytes(
        (
            f"Modelo {modelo}",
            f"Ejercicio: {_receipt_year()} Periodo: {period}",
            f"NIF: {tax_id}",
            "Fecha y hora de presentacion: 2026-04-20 10:30:00",
            f"Codigo Seguro de Verificacion: {_HELD_CSV}",
            "https://sede.agenciatributaria.gob.es/",
            "Tipo de declaracion: NEGATIVA",
        ),
        ("Resultado de la autoliquidacion ([17] - [18]) ........ 19 0,00",),
    )


def _store_receipt(source: Path, *, csv: str = _HELD_CSV):
    return invoke_cached_cli(
        [
            "--format", "json", "--language", "en",
            "app", "live", "justificante", "import",
            "--modelo", "130", "--year", _receipt_year(), "--period", "1T",
            "--file", str(source), "--csv", csv,
        ],
    )  # fmt: skip


def test_held_zero_receipt_is_stored_locally_and_can_back_a_filed_record(tmp_path: Path) -> None:
    tax_id = parse_justificante(_RECEIPT).tax_id
    _create_profile(tax_id)
    work_unit_id = _create_work("130")
    source = tmp_path / "held-zero.pdf"
    content = _held_receipt(tax_id)
    source.write_bytes(content)
    assert parse_justificante(source).total_a_ingresar == 0

    stored = _store_receipt(source)

    assert stored.exit_code == 0, stored.output
    payload = unwrap_schema_envelope(stored.output)
    assert payload["source_kind"] == "aeat_sede_justificante", stored.output
    assert payload["expediente_id"] is None, stored.output
    assert payload["pdf_sha256"] == sha256(content).hexdigest(), stored.output
    assert payload["justificante_metadata_registered"] is True, stored.output
    assert payload["filing_evidence_stamped"] is False, stored.output
    repeated = _store_receipt(source)
    assert repeated.exit_code == 0, repeated.output
    assert unwrap_schema_envelope(repeated.output)["snapshot_id"] == payload["snapshot_id"]
    viewed = invoke_cached_cli(["--format", "json", "app", "live", "justificante", "view", payload["snapshot_id"]])
    assert viewed.exit_code == 0, viewed.output
    assert unwrap_schema_envelope(viewed.output)["source_kind"] == "aeat_sede_justificante"

    filed = invoke_cached_cli(
        [
            "--format", "json", "app", "modelo", "filing-record", "import", work_unit_id,
            "--evidence-kind", "aeat_justificante_pdf", "--evidence-id", _HELD_CSV,
            "--set", "19=0.00",
        ],
    )  # fmt: skip
    assert filed.exit_code == 0, filed.output
    filed_payload = unwrap_schema_envelope(filed.output)
    assert filed_payload["external_evidence"]["kind"] == "aeat_justificante_pdf", filed.output
    assert filed_payload["confirmation"] == "confirmada", filed.output


@pytest.mark.parametrize("mismatch", ["csv", "taxpayer", "period", "modelo"])
def test_a_held_receipt_with_wrong_identity_leaves_no_capture(tmp_path: Path, mismatch: str) -> None:
    tax_id = parse_justificante(_RECEIPT).tax_id
    _create_profile(tax_id)
    source = tmp_path / "wrong-receipt.pdf"
    other_tax_id = "00000000T" if tax_id != "00000000T" else "X0001500M"
    source.write_bytes(
        _held_receipt(
            other_tax_id if mismatch == "taxpayer" else tax_id,
            period="2T" if mismatch == "period" else "1T",
            modelo="303" if mismatch == "modelo" else "130",
        )
    )

    refused = _store_receipt(source, csv="WRONGCSV1234" if mismatch == "csv" else _HELD_CSV)

    assert refused.exit_code != 0, refused.output
    error = json.loads(refused.output)["error"]
    assert error["code"] == "REFUSED_APPLICATION_LIVE_INPUT", refused.output
    listed = invoke_cached_cli(["--format", "json", "app", "live", "justificante", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["count"] == 0, listed.output


def test_missing_receipt_record_names_both_live_and_local_capture_doors() -> None:
    _create_profile(parse_justificante(_RECEIPT).tax_id)
    work_unit_id = _create_work("130")
    imported = invoke_cached_cli(
        [
            "--format", "json", "--language", "en",
            "app", "modelo", "filing-record", "import", work_unit_id,
            "--evidence-kind", "aeat_justificante_pdf", "--evidence-id", _HELD_CSV,
            "--set", "19=0.00",
        ],
    )  # fmt: skip

    assert imported.exit_code != 0, imported.output
    message = json.loads(imported.output)["error"]["message"]
    assert "aeat app live justificante import" in message, imported.output
    assert "aeat app live justificante pull" in message, imported.output


def test_unreadable_held_receipt_is_refused_before_any_capture(tmp_path: Path) -> None:
    _create_profile(parse_justificante(_RECEIPT).tax_id)
    source = tmp_path / "not-a-receipt.pdf"
    source.write_bytes(text_pdf_bytes(("A declaration copy with no filing receipt",)))

    imported = _store_receipt(source)

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_EVIDENCE_INVALID", imported.output
    assert "No receipt has been stored" in error["message"], imported.output
    listed = invoke_cached_cli(["--format", "json", "app", "live", "justificante", "list"])
    assert listed.exit_code == 0, listed.output
    assert unwrap_schema_envelope(listed.output)["count"] == 0, listed.output
