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
- A PDF statement the grounding refused was "has a movement that is not a valid
  transaction" too, in a dry run as well. Each printed line it is refused over
  is now named by page and line with its field and problem, with what refuses
  the statement as a whole, and the refusal says how to bring the movements in.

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
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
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
    # Neither a concepto nor a beneficiario describes this movement.
    "12/04/2026;12/04/2026;;;-10,00;3475,75;EUR\n"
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
    def where(row: int) -> str:
        return tr("transactions.import.row_location.row", locale="es", row=row)

    def field(name: str) -> str:
        return tr(f"transactions.import.row_field.{name}", locale="es")

    return [
        tr("transactions.import.row_finding.missing", locale="es", where=where(5), field=field("booked_date")),
        tr("transactions.import.row_finding.missing", locale="es", where=where(6), field=field("description")),
        tr("transactions.import.row_finding.unreadable", locale="es", where=where(7), field=field("amount")),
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
    assert json.loads(listed.output)["result"]["items"] == []


def test_blank_value_dates_and_counterparties_import(tmp_path: Path) -> None:
    """Neither blank is a refusal: every row imports, the blank value date stays blank."""
    statement = _statement(tmp_path, _GOOD_ROWS)

    exit_code, envelope = _import(statement, "csv", dry_run=False)

    assert exit_code == 0, envelope
    assert envelope["result"]["imported"] == 3
    listed = invoke(["--format", "json", "app", "ledger", "list"])
    rows = json.loads(listed.output)["result"]["items"]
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


_YEAR = filing_year_envelope().horizon
"""A supported year for the refused statement's movements, read from the registry envelope."""


def _statement_reply(*, fee_amount: str | None) -> str:
    """The reader's reply for the refused statement: every movement, the bank fee with ``fee_amount``."""

    def movement(booked: str, amount: str | None, description: str, direction: str) -> dict[str, object]:
        return {
            "booked_date": booked,
            "value_date": None,
            "description": description,
            "counterparty": None,
            "amount": amount,
            "direction": direction,
            "balance": None,
        }

    return json.dumps(
        {
            "movements": [
                movement(f"05/03/{_YEAR}", "-40,00", "Factura proveedor", "out"),
                movement(f"06/03/{_YEAR}", "15,00", "Cobro cliente", "in"),
                movement(f"07/03/{_YEAR}", fee_amount, "Comision", "out"),
            ],
            "opening_balance": "100,00",
            "closing_balance": "72,50",
            "currency": "EUR",
        }
    )


def _refused_pdf(path: Path) -> Path:
    path.write_bytes(
        multi_page_text_pdf_bytes(
            (
                "Saldo anterior 100,00 EUR",
                f"05/03/{_YEAR} Factura proveedor -40,00",
                f"06/03/{_YEAR} Cobro cliente 15,00",
                f"07/03/{_YEAR} Comision -2,50",
                "Saldo final 72,50 EUR",
            ),
        )
    )
    return path


def _refused_pdf_words() -> list[str]:
    """The balances, the unsigned credit no balance now confirms, and the fee line the reader left out."""
    unsigned = tr("transactions.import.row_location.page_line", locale="es", page=1, line=3)
    fee = tr("transactions.import.row_location.page_line", locale="es", page=1, line=4)
    direction = tr("transactions.import.row_field.direction", locale="es")
    return [
        tr("transactions.import.statement_problem.balances_contradicted", locale="es"),
        tr("transactions.import.row_finding.unconfirmed", locale="es", where=unsigned, field=direction),
        tr("transactions.import.row_finding.unaccounted", locale="es", where=fee),
    ]


def test_a_pdf_statement_dry_run_names_each_line_it_is_refused_over_and_imports_nothing(tmp_path: Path) -> None:
    """The reader missed one amount: the preview names the balances and each line they leave unproven, by page and line.

    With the balances contradicted, the printed credit carries no sign of its
    own to confirm the reader's direction, so it is named beside the fee line.
    """
    statement = _refused_pdf(tmp_path / "extracto.pdf")

    with serving_portable_agent(RecordingModelRuns(lane=ON_HOST_LANE, replies=(_statement_reply(fee_amount=None),))):
        exit_code, envelope = _import(statement, "pdf", dry_run=True)

    assert exit_code == 0, envelope
    (notice,) = [item for item in envelope["notices"] if item["code"] == "ledger.import.file_refused"]
    context = notice["context"]
    assert context["reason_code"] == "invalid_rows"
    assert context["invalid_rows"] == "2"
    assert context["valid_rows"] == "1"
    assert context["rows"] == "; ".join(_refused_pdf_words())
    assert notice["message"] == tr("cli.ledger.import.file_refused_invalid_lines", locale="es", file="extracto.pdf")
    assert envelope["result"]["imported"] == 0


def test_a_pdf_statement_real_import_refuses_naming_each_line_and_the_way_in(tmp_path: Path) -> None:
    """A real import refuses the same statement whole, naming the line, the balances and how to bring it in."""
    statement = _refused_pdf(tmp_path / "extracto.pdf")

    with serving_portable_agent(RecordingModelRuns(lane=ON_HOST_LANE, replies=(_statement_reply(fee_amount=None),))):
        exit_code, envelope = _import(statement, "pdf", dry_run=False)

    assert exit_code != 0, envelope
    error = envelope["error"]
    assert error["code"] == "REFUSED_LEDGER_IMPORT_ROWS_INVALID"
    assert error["message"] == tr(
        "cli.ledger.import.statement_lines_invalid",
        locale="es",
        file="extracto.pdf",
        rows="; ".join(_refused_pdf_words()),
    )
    listed = invoke(["--format", "json", "app", "ledger", "list"])
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["result"]["items"] == []


def test_the_same_pdf_statement_read_whole_imports_every_movement(tmp_path: Path) -> None:
    """With every amount read the balances agree and the three movements import."""
    statement = _refused_pdf(tmp_path / "extracto.pdf")

    with serving_portable_agent(RecordingModelRuns(lane=ON_HOST_LANE, replies=(_statement_reply(fee_amount="-2,50"),))):
        exit_code, envelope = _import(statement, "pdf", dry_run=False)

    assert exit_code == 0, envelope
    assert envelope["result"]["imported"] == 3
