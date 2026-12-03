"""Real-CLI regressions for three statement-import refusals that named nothing useful.

- A CSV with one row that is not a movement was refused whole as "has a movement
  that is not a valid transaction", naming no row, field or reason, even in a
  dry run. Every invalid row is now named with its field and problem; a dry run
  reports them with the count of rows read, and a real import keeps refusing the
  file, listing them. A blank value date or a blank counterparty is no problem.
- A PDF statement whose reading role has no picked model was refused as "the
  model you picked is not available right now; try again". No model was picked:
  the refusal now says so and carries the step to choose one.
- A folder of PDF statements under ``--provider pdf`` was "no importable files",
  while one PDF from it reached the reader. The folder now admits what the
  provider reads.

Drives the real Typer CLI tree, a real encrypted bucket session, the real
operation and the real composed statement reader; the agent service is the
recording stand-in the portable runtime relays each model run to.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from cadrumo.adapters.outbound.llm.tests.model_run_support import ON_HOST_LANE, RecordingModelRuns
from cadrumo.core.i18n.render import tr
from cadrumo.tests.pdf_fixtures import multi_page_text_pdf_bytes
from cadrumo_client.contracts.model_runs import ModelRunRefusalCode

from .ledger_ux_support import invoke, ledger_ux_bucket_session
from .portable_human_cli_runtime import serving_portable_agent

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]
__all__ = ["ledger_ux_bucket_session"]

_HEADER = "Fecha operación;Fecha valor;Concepto;Beneficiario;Importe;Saldo;Moneda\n"
_GOOD_ROWS = (
    "08/04/2026;08/04/2026;Transferencia recibida CLIENTE UNO;Cliente Uno SL;1500,25;4300,75;EUR\n"
    # A blank value date: the row keeps none and is read on its booking date.
    "09/04/2026;;Pago alquiler oficina;Arrendador SL;-800,00;3500,75;EUR\n"
    # A blank counterparty: the column is optional.
    "10/04/2026;10/04/2026;Comision mantenimiento;;-5,00;3495,75;EUR\n"
)
# File rows 5, 6 and 7 (the header is row 1).
_INVALID_ROWS = (
    ";11/04/2026;Sin fecha de operacion;Proveedor SL;-10,00;3485,75;EUR\n"
    "12/04/2026;12/04/2026;;Proveedor SL;-10,00;3475,75;EUR\n"
    "13/04/2026;13/04/2026;Importe ilegible;Proveedor SL;diez;3465,75;EUR\n"
)


def _statement(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "extracto.csv"
    path.write_text(_HEADER + body, encoding="utf-8")
    return path


def _import(path: Path, provider: str, *, dry_run: bool) -> tuple[int, dict[str, Any]]:
    args = ["--language", "es", "--format", "json", "app", "ledger", "import", "--file", str(path), "--provider"]
    args.append(provider)
    if dry_run:
        args.append("--dry-run")
    result = invoke(args)
    return result.exit_code, json.loads(result.output)


def _row_words() -> list[str]:
    return [
        tr(
            "cli.ledger.import.row_finding.missing",
            locale="es",
            row=5,
            field=tr("cli.ledger.import.row_field.booked_date", locale="es"),
        ),
        tr(
            "cli.ledger.import.row_finding.missing",
            locale="es",
            row=6,
            field=tr("cli.ledger.import.row_field.description", locale="es"),
        ),
        tr(
            "cli.ledger.import.row_finding.unreadable",
            locale="es",
            row=7,
            field=tr("cli.ledger.import.row_field.amount", locale="es"),
        ),
    ]


def test_a_dry_run_names_every_invalid_row_with_its_field_and_the_rows_it_read(tmp_path: Path) -> None:
    """The preview lists each invalid row in words and counts the rows that are movements."""
    statement = _statement(tmp_path, _GOOD_ROWS + _INVALID_ROWS)

    exit_code, envelope = _import(statement, "csv", dry_run=True)

    assert exit_code == 0, envelope
    (notice,) = [item for item in envelope["notices"] if item["code"] == "ledger.import.file_refused"]
    context = notice["context"]
    assert context["reason_code"] == "invalid_rows"
    assert context["invalid_rows"] == "3"
    assert context["valid_rows"] == "3"
    assert context["rows"] == "; ".join(_row_words())
    assert notice["message"] == tr(
        "cli.ledger.import.file_refused_invalid_rows", locale="es", file="extracto.csv", invalid=3, valid=3
    )


def test_a_real_import_refuses_the_file_while_any_row_is_invalid_and_lists_the_rows(tmp_path: Path) -> None:
    """No row is skipped in silence: nothing is imported and every invalid row is named."""
    statement = _statement(tmp_path, _GOOD_ROWS + _INVALID_ROWS)

    exit_code, envelope = _import(statement, "csv", dry_run=False)

    assert exit_code != 0, envelope
    error = envelope["error"]
    assert error["code"] == "REFUSED_LEDGER_IMPORT_ROWS_INVALID"
    assert error["message"] == tr(
        "cli.ledger.import.statement_rows_invalid",
        locale="es",
        file="extracto.csv",
        invalid=3,
        rows="; ".join(_row_words()),
    )
    listed = invoke(["--format", "json", "app", "ledger", "list"])
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["result"]["rows"] == []


def test_blank_value_dates_and_counterparties_import(tmp_path: Path) -> None:
    """Neither blank is a refusal: every row imports, the blank value date stays blank."""
    statement = _statement(tmp_path, _GOOD_ROWS)

    exit_code, envelope = _import(statement, "csv", dry_run=False)

    assert exit_code == 0, envelope
    assert envelope["result"]["imported"] == 3
    listed = invoke(["--format", "json", "app", "ledger", "list"])
    rows = json.loads(listed.output)["result"]["rows"]
    assert len(rows) == 3


@contextmanager
def _agent(refusal: ModelRunRefusalCode) -> Generator[RecordingModelRuns]:
    service = RecordingModelRuns(lane=ON_HOST_LANE, lookup_refusal=refusal)
    with serving_portable_agent(service):
        yield service


def _two_page_statement(path: Path) -> Path:
    path.write_bytes(
        multi_page_text_pdf_bytes(
            ("Extracto de cuenta", "Saldo anterior 1.000,00", "08/04/2026 Transferencia 100,00 1.100,00"),
            ("09/04/2026 Recibo luz -50,00 1.050,00", "Saldo final 1.050,00"),
        )
    )
    return path


def test_a_pdf_statement_with_no_picked_reading_model_says_so_and_carries_the_step(tmp_path: Path) -> None:
    """No model was picked: the refusal says that, not "unavailable, try later", and serves the step."""
    statement = _two_page_statement(tmp_path / "extracto.pdf")

    with _agent(ModelRunRefusalCode.NO_SELECTION) as service:
        exit_code, envelope = _import(statement, "pdf", dry_run=True)

    assert exit_code != 0, envelope
    assert service.runs == []
    error = envelope["error"]
    assert error["code"] == "REFUSED_LEDGER_IMPORT_READER"
    assert error["category"] == "REFUSED"
    where = tr("cli.ledger.import.next_step.choose_reading_model", locale="es")
    # The command line chooses no model: it names the desktop's own path to the choice.
    assert "Agente > Ajustes del agente > Modelos por tarea > Extracción" in where
    assert error["message"] == tr(
        "cli.ledger.import.file_reading_model_not_chosen", locale="es", file="extracto.pdf", next_step_words=where
    )
    assert where in error["message"]
    assert error["context"]["next_step"] == "choose_reading_model"
    assert error["context"]["next_step_words"] == where
    assert error["action"]["evidence"][0]["values"]["role_selection_required"] is True


def test_an_unavailable_reading_lane_keeps_its_own_sentence_and_serves_no_choice(tmp_path: Path) -> None:
    """A picked model whose lane cannot run is not a model left unpicked."""
    statement = _two_page_statement(tmp_path / "extracto.pdf")

    with _agent(ModelRunRefusalCode.LANE_UNAVAILABLE):
        exit_code, envelope = _import(statement, "pdf", dry_run=True)

    assert exit_code != 0, envelope
    error = envelope["error"]
    assert error["message"] == tr("cli.ledger.import.file_reader_unavailable", locale="es", file="extracto.pdf")
    assert "next_step" not in (error["context"] or {})


def test_a_folder_of_pdf_statements_reaches_the_reader_like_one_statement(tmp_path: Path) -> None:
    """The folder admits the PDFs ``pdf`` reads; each is refused by the reader, not "no importable files"."""
    folder = tmp_path / "extractos"
    folder.mkdir()
    _two_page_statement(folder / "a_abril.pdf")
    _two_page_statement(folder / "b_mayo.pdf")
    (folder / "notas.txt").write_text("no es un extracto", encoding="utf-8")

    with _agent(ModelRunRefusalCode.NO_SELECTION):
        exit_code, envelope = _import(folder, "pdf", dry_run=True)

    assert exit_code != 0, envelope
    assert "empty_directory" not in json.dumps(envelope)
    error = envelope["error"]
    assert error["code"] == "REFUSED_LEDGER_IMPORT_READER"
    assert error["message"] == tr(
        "cli.ledger.import.file_reading_model_not_chosen",
        locale="es",
        file="a_abril.pdf",
        next_step_words=tr("cli.ledger.import.next_step.choose_reading_model", locale="es"),
    )
