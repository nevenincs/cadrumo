"""Reconcile import through the real CLI: what it refuses, and what it says when it cannot compare."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from cadrumo.adapters.inbound.justificante.parser import parse_justificante
from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_cli_backend,
)
from cadrumo.core.config import load_settings
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.justificante.schema import Justificante
from cadrumo.entrypoints.cli.tests.cli_fixture_worlds import invoke_filing_import
from cadrumo.tests.cli_envelope import unwrap_envelope_notices, unwrap_schema_envelope
from cadrumo.tests.handed_pipe import handed_pipe_descriptor
from cadrumo.tests.inventory import FIXTURES_DIR
from cadrumo.tests.pdf_fixtures import multi_page_text_pdf_bytes, text_pdf_bytes
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import native_cli_profile_scope

from ...native_profile_facts import native_general_iva_facts
from .cli_runner import cadrumo_click_command, invoke_cached_cli, semantic_cli_output, structured_result_channel

__all__ = ["isolated_cli_backend"]

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

#: A synthetic Modelo 130 receipt; its taxpayer is the profile registered below.
_RECEIPT = FIXTURES_DIR / "justificantes" / "modelo_130_2026Q1.pdf"


@pytest.fixture
def receipt(authority_operation: PinnedAuthorityOperation) -> Justificante:
    """The synthetic receipt read under the test's pinned operation."""
    return parse_justificante(_RECEIPT, authority=authority_operation)


@pytest.fixture
def receipt_year(receipt: Justificante) -> str:
    """The exercise the receipt states, so the work unit is addressed by the receipt's own coordinates."""
    assert receipt.ejercicio is not None
    return receipt.ejercicio


def _create_profile(tax_id: str, year: str) -> None:
    register_cli_profile(
        label="operator",
        facts={
            **native_general_iva_facts(),
            "identity.tax_id": tax_id,
            "identity.name": "Daniel",
            "identity.surnames": "Persona",
            "activities.description": "consultoria",
            "censo.activity_start_date": f"{year}-01-01",
            "taxpayer_type.irpf_income_categories": "actividad_economica",
            "irpf.estimation_regime": "directa_simplificada",
            "taxpayer_type.fiscal_residency": "resident_irpf",
            "tax_residence.ccaa": "madrid",
        },
        log_in=False,
    )


def _create_work(modelo: str, year: str) -> str:
    created = invoke_cached_cli(
        [
            "--format", "json",
            "app", "modelo", "work", "create",
            "--modelo", modelo, "--year", year, "--period", "1T",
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


def test_a_matching_receipt_with_nothing_calculated_is_refused_and_opens_the_calculation(
    receipt: Justificante, receipt_year: str
) -> None:
    """A ``matches`` with nothing compared would be false reassurance, so the import is refused."""
    _create_profile(receipt.tax_id, receipt_year)
    work_unit_id = _create_work("130", receipt_year)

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
    assert unwrap_schema_envelope(history.output)["total"] == 0


def test_a_receipt_for_another_modelo_still_reports_the_mismatch_and_says_totals_were_not_compared(
    receipt: Justificante, receipt_year: str
) -> None:
    """An identity disagreement is a real result; the uncompared totals are told in catalogue words."""
    _create_profile(receipt.tax_id, receipt_year)
    work_unit_id = _create_work("303", receipt_year)

    imported = _import(work_unit_id, _RECEIPT)

    assert imported.exit_code == 0, imported.output
    assert unwrap_schema_envelope(imported.output)["verdict"] == "mismatches"
    notices = unwrap_envelope_notices(imported.output)
    totals = [notice for notice in notices if notice["code"] == "totals_not_reconciled"]
    assert totals, imported.output
    assert "verdict reflects receipt identity only" not in totals[0]["message"], totals
    assert "303" in totals[0]["message"]


def test_an_unreadable_receipt_names_the_kind_option_and_its_values(
    tmp_path: Path, receipt: Justificante, receipt_year: str
) -> None:
    """The refusal names ``--kind`` and both evidence kinds it accepts."""
    _create_profile(receipt.tax_id, receipt_year)
    work_unit_id = _create_work("130", receipt_year)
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


def _declaration_with_blank_compensation_boxes(tax_id: str, year: str) -> bytes:
    """A synthetic four-page 303 declaration whose compensation boxes print no value.

    A blank box leaves only its own printed number on the line, so the reading
    falls below the profile's coverage and the import is refused.
    """
    return multi_page_text_pdf_bytes(
        (
            "Modelo 303 Autoliquidacion Impuesto sobre el Valor Anadido",
            f"Identificacion (1) NIF: {tax_id}",
            f"Devengo (2) Ejercicio {year} Periodo 1T",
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


def test_a_declaration_with_unreadable_boxes_names_each_box_by_its_printed_number(
    tmp_path: Path, receipt: Justificante, receipt_year: str
) -> None:
    """The refusal tells which boxes could not be read, by the numbers the form prints, never internal ids."""
    tax_id = receipt.tax_id
    _create_profile(tax_id, receipt_year)
    work_unit_id = _create_work("303", receipt_year)
    declaration = tmp_path / "declaracion.pdf"
    declaration.write_bytes(_declaration_with_blank_compensation_boxes(tax_id, receipt_year))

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


def test_a_selected_rectification_refuses_without_a_circular_kind_hint(
    tmp_path: Path, receipt: Justificante, receipt_year: str
) -> None:
    _create_profile(receipt.tax_id, receipt_year)
    work_unit_id = _create_work("303", receipt_year)
    declaration = tmp_path / "rectificativa.pdf"
    declaration.write_bytes(text_pdf_bytes(("Modelo 303", "Autoliquidacion rectificativa X")))

    imported = _import(work_unit_id, declaration, "--kind", "declaration")

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_EVIDENCE_INVALID", imported.output
    assert "Rectifying declarations are not supported yet" in error["message"], imported.output
    assert "--kind declaration" not in error["message"], imported.output


_HELD_CSV = "SYNTHETIC130ZERO1"


def _held_receipt(tax_id: str, year: str, *, period: str = "1T", modelo: str = "130") -> bytes:
    return multi_page_text_pdf_bytes(
        (
            f"Modelo {modelo}",
            f"Ejercicio: {year} Periodo: {period}",
            f"NIF: {tax_id}",
            "Fecha y hora de presentacion: 2026-04-20 10:30:00",
            f"Codigo Seguro de Verificacion: {_HELD_CSV}",
            "https://sede.agenciatributaria.gob.es/",
            "Tipo de declaracion: NEGATIVA",
        ),
        ("Resultado de la autoliquidacion ([17] - [18]) ........ 19 0,00",),
    )


def _receipt_import_args(source: Path, year: str) -> tuple[str, ...]:
    return (
        "app", "live", "justificante", "import",
        "--modelo", "130", "--year", year, "--period", "1T",
        "--file", str(source),
    )  # fmt: skip


def _store_receipt(
    source: Path,
    year: str,
    *,
    csv: str = _HELD_CSV,
    label: str = "operator",
    passphrase: str | None = None,
    output_format: str = "json",
    csv_on_stdin: bool = False,
) -> Result:
    if passphrase is None:
        passphrase = load_settings().cadrumo_dev_test_database_password.get_secret_value()
    with (
        handed_pipe_descriptor(json.dumps({"profile_passphrase": passphrase}).encode("utf-8")) as profile_fd,
        handed_pipe_descriptor(json.dumps({"csv": csv}).encode("utf-8")) as csv_fd,
    ):
        args = (
            "--format", output_format, "--language", "en", "--profile", label,
            "--profile-secrets-fd", str(profile_fd), *_receipt_import_args(source, year),
        )  # fmt: skip
        if csv_on_stdin:
            with os.fdopen(os.dup(csv_fd), "rb") as stream:
                arguments = (*args, "--secrets-stdin")
                invoked = CliRunner().invoke(cadrumo_click_command(), arguments, input=stream)
                result = structured_result_channel(invoked, arguments)
        else:
            result = invoke_cached_cli((*args, "--secrets-fd", str(csv_fd)))
    assert passphrase not in result.stdout + result.stderr
    assert csv not in result.stdout + result.stderr
    assert _HELD_CSV not in result.stdout + result.stderr
    return result


def _list_receipts() -> dict[str, Any]:
    listed = invoke_cached_cli(["--format", "json", "app", "live", "justificante", "list"])
    assert listed.exit_code == 0, listed.output
    return unwrap_schema_envelope(listed.output)


def test_held_zero_receipt_is_stored_locally_and_can_back_a_filed_record(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    receipt: Justificante,
    receipt_year: str,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    tax_id = receipt.tax_id
    _create_profile(tax_id, receipt_year)
    work_unit_id = _create_work("130", receipt_year)
    source = tmp_path / "held-zero.pdf"
    content = _held_receipt(tax_id, receipt_year)
    source.write_bytes(content)
    assert parse_justificante(source, authority=authority_operation).total_a_ingresar == 0

    stored = _store_receipt(source, receipt_year)

    assert stored.exit_code == 0, stored.output
    payload = unwrap_schema_envelope(stored.output)
    assert payload["source_kind"] == "aeat_sede_justificante", stored.output
    assert "csv" not in payload
    assert payload["expediente_id"] is None, stored.output
    assert payload["pdf_sha256"] == sha256(content).hexdigest(), stored.output
    assert payload["justificante_metadata_registered"] is True, stored.output
    assert payload["filing_evidence_stamped"] is False, stored.output
    repeated = _store_receipt(source, receipt_year)
    assert repeated.exit_code == 0, repeated.output
    assert unwrap_schema_envelope(repeated.output)["snapshot_id"] == payload["snapshot_id"]
    assert _list_receipts()["total"] == 1
    leaking_loggers = [record.name for record in caplog.records if _HELD_CSV in record.getMessage()]
    assert not leaking_loggers, leaking_loggers
    viewed = invoke_cached_cli(["--format", "json", "app", "live", "justificante", "view", payload["snapshot_id"]])
    assert viewed.exit_code == 0, viewed.output
    assert unwrap_schema_envelope(viewed.output)["source_kind"] == "aeat_sede_justificante"

    amounts = "19=0.00\n01=984531.27"

    def import_filing(csv: str, *options: str, output_format: str = "json") -> Result:
        return invoke_filing_import(
            invoke_cached_cli,
            work_unit_id=work_unit_id,
            evidence_kind="aeat_justificante_pdf",
            evidence_reference_id=csv,
            casilla_values=amounts,
            options=options,
            output_format=output_format,
        )

    wrong_reference = "UNAPPROVEDCSV1234"
    refused = import_filing(wrong_reference)
    assert refused.exit_code != 0, refused.output
    assert wrong_reference not in refused.output
    assert "984531.27" not in refused.output
    records = invoke_cached_cli(("--format", "json", "app", "modelo", "filing-record", "list"))
    assert unwrap_schema_envelope(records.output)["record_count"] == 0

    filed = import_filing(_HELD_CSV, "--declared-kind", "original")
    assert filed.exit_code == 0, filed.output
    filed_payload = unwrap_schema_envelope(filed.output)
    assert filed_payload["external_evidence"]["kind"] == "aeat_justificante_pdf", filed.output
    assert filed_payload["confirmation"] == "confirmada", filed.output
    assert filed_payload["declaration_kind"] == "original"
    assert _HELD_CSV not in filed.output
    assert "984531.27" not in filed.output

    duplicate = import_filing(_HELD_CSV)
    assert duplicate.exit_code == 0, duplicate.output
    duplicate_payload = unwrap_schema_envelope(duplicate.output)
    assert duplicate_payload["filing_record_id"] == filed_payload["filing_record_id"]
    assert duplicate_payload["reconciliation"]["outcome"] == "already_recorded"
    text_duplicate = import_filing(_HELD_CSV, output_format="text")
    assert text_duplicate.exit_code == 0, text_duplicate.output
    assert filed_payload["filing_record_id"] in text_duplicate.output
    for output in (filed.output, duplicate.output, text_duplicate.output, caplog.text):
        assert _HELD_CSV not in output
        assert wrong_reference not in output
        assert "984531.27" not in output


@pytest.mark.parametrize("mismatch", ["csv", "taxpayer", "period", "modelo"])
def test_a_held_receipt_with_wrong_identity_leaves_no_capture(
    tmp_path: Path, mismatch: str, caplog: pytest.LogCaptureFixture, receipt: Justificante, receipt_year: str
) -> None:
    tax_id = receipt.tax_id
    _create_profile(tax_id, receipt_year)
    source = tmp_path / "wrong-receipt.pdf"
    other_tax_id = "00000000T" if tax_id != "00000000T" else "X0001500M"
    source.write_bytes(
        _held_receipt(
            other_tax_id if mismatch == "taxpayer" else tax_id,
            receipt_year,
            period="2T" if mismatch == "period" else "1T",
            modelo="303" if mismatch == "modelo" else "130",
        )
    )

    assert _list_receipts()["total"] == 0
    expected_csv = "WRONGCSV1234" if mismatch == "csv" else _HELD_CSV
    refused = _store_receipt(source, receipt_year, csv=expected_csv)

    assert refused.exit_code != 0, refused.output
    error = json.loads(refused.output)["error"]
    assert error["code"] == "REFUSED_APPLICATION_LIVE_INPUT", refused.output
    if mismatch == "csv":
        assert "does not match the expected CSV" in error["message"]
    assert expected_csv not in caplog.text
    assert _HELD_CSV not in caplog.text
    assert _list_receipts()["total"] == 0


def test_missing_receipt_record_names_both_live_and_local_capture_doors(
    receipt: Justificante, receipt_year: str
) -> None:
    _create_profile(receipt.tax_id, receipt_year)
    work_unit_id = _create_work("130", receipt_year)
    imported = invoke_filing_import(
        invoke_cached_cli,
        work_unit_id=work_unit_id,
        evidence_kind="aeat_justificante_pdf",
        evidence_reference_id=_HELD_CSV,
        casilla_values="19=0.00",
    )

    assert imported.exit_code != 0, imported.output
    message = json.loads(imported.output)["error"]["message"]
    assert "aeat app live justificante import" in message, imported.output
    assert "--secrets-stdin" in message
    assert "--csv" not in message
    assert "aeat app live justificante pull" in message, imported.output
    assert _HELD_CSV not in imported.output


def test_unreadable_held_receipt_is_refused_before_any_capture(
    tmp_path: Path, receipt: Justificante, receipt_year: str
) -> None:
    _create_profile(receipt.tax_id, receipt_year)
    source = tmp_path / "not-a-receipt.pdf"
    source.write_bytes(text_pdf_bytes(("A declaration copy with no filing receipt",)))

    assert _list_receipts()["total"] == 0
    imported = _store_receipt(source, receipt_year)

    assert imported.exit_code != 0, imported.output
    error = json.loads(imported.output)["error"]
    assert error["code"] == "REFUSED_RECONCILIATION_EVIDENCE_INVALID", imported.output
    assert "No receipt has been stored" in error["message"], imported.output
    assert _list_receipts()["total"] == 0


def test_held_receipt_import_help_and_legacy_option_do_not_echo_the_code(tmp_path: Path, receipt_year: str) -> None:
    args = ("--language", "en", *_receipt_import_args(tmp_path / "held.pdf", receipt_year))
    help_result = invoke_cached_cli((*args, "--help"))
    assert help_result.exit_code == 0, help_result.output
    help_text = semantic_cli_output(help_result)
    assert "--secrets-stdin" in help_text
    assert "--secrets-fd" in help_text
    assert "field named `csv`" in " ".join(help_text.split())
    assert "--csv" not in help_text

    for legacy_args in (("--csv", _HELD_CSV), (f"--csv={_HELD_CSV}",)):
        legacy = invoke_cached_cli((*args, *legacy_args))
        assert legacy.exit_code != 0
        assert _HELD_CSV not in legacy.output


def test_held_receipt_import_refuses_shared_stdin_before_reading_it(tmp_path: Path, receipt_year: str) -> None:
    result = invoke_cached_cli(
        (
            "--format", "json", "--language", "en", "--profile", "operator", "--profile-secrets-stdin",
            *_receipt_import_args(tmp_path / "held.pdf", receipt_year), "--secrets-stdin",
        ),
        input=json.dumps({"csv": _HELD_CSV}),
    )  # fmt: skip
    assert result.exit_code != 0
    assert "Standard input cannot carry both" in result.output
    assert _HELD_CSV not in result.output


def test_held_receipt_import_requires_the_protected_csv_payload(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, receipt: Justificante, receipt_year: str
) -> None:
    _create_profile(receipt.tax_id, receipt_year)
    assert _list_receipts()["total"] == 0
    args = ("--language", "en", *_receipt_import_args(tmp_path / "held.pdf", receipt_year))

    missing = invoke_cached_cli(("--format", "json", *args))
    assert missing.exit_code != 0
    assert "--secrets-stdin or --secrets-fd" in json.loads(missing.output)["error"]["message"]

    refused = _store_receipt(tmp_path / "held.pdf", receipt_year, csv=f"{_HELD_CSV}!")
    assert refused.exit_code != 0
    assert "Supply a valid verification code" in json.loads(refused.output)["error"]["message"]
    assert _HELD_CSV not in caplog.text
    assert _list_receipts()["total"] == 0


def test_native_held_receipt_import_uses_distinct_profile_and_csv_channels(
    tmp_path: Path, receipt: Justificante, receipt_year: str
) -> None:
    tax_id = receipt.tax_id
    content = _held_receipt(tax_id, receipt_year)
    source = tmp_path / "native-held-receipt.pdf"
    source.write_bytes(content)
    with native_cli_profile_scope(tmp_path) as profile:
        label = "native-held-receipt"
        profile.register(label=label, facts={**native_general_iva_facts(), "identity.tax_id": tax_id})
        close_active_bucket_session()
        stored = _store_receipt(source, receipt_year, label=label, passphrase=profile.passphrase, csv_on_stdin=True)
        assert stored.exit_code == 0, stored.output
        payload = unwrap_schema_envelope(stored.output)
        assert payload["pdf_sha256"] == sha256(content).hexdigest()
        assert payload["justificante_metadata_registered"] is True
        assert "csv" not in payload

        repeated = _store_receipt(
            source,
            receipt_year,
            label=label,
            passphrase=profile.passphrase,
            output_format="text",
            csv=f" {_HELD_CSV.lower()} ",
        )
        assert repeated.exit_code == 0, repeated.output
        assert payload["snapshot_id"] in repeated.output

        refused = _store_receipt(source, receipt_year, label=label, passphrase=profile.passphrase, csv="WRONGCSV1234")
        assert refused.exit_code != 0, refused.output
        assert json.loads(refused.output)["error"]["code"] == "REFUSED_APPLICATION_LIVE_INPUT"
