"""A statement CSV is read by the columns its header names, and what it cannot hold is named, never lost.

A description that prints several `` | `` separators once made ``|`` outscore
``,`` as the delimiter of a short file, so the header was lost and the file was
refused with no row named. A zero-amount row moves no money: it is set aside and
named rather than refusing its statement. A table refused as a whole names why.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from ......application.ledger.import_ports import (
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerImportStatementProblem,
)
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ..csv import CsvProvider

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

# A card movement as a bank export prints it: every detail joined by " | ", ending in an empty segment.
_PIPED_DESCRIPTION = " | ".join(
    (
        "CAFETERIA EJEMPLO SL",
        "Tarjeta de débito • Compras en comercios",
        "-12,50€",
        "Importe original 300.00 XYZ",
        "Tipo de cambio 0.04167",
        "-12,50€",
        "Extracto bancario Nº 03/2026",
        "Saldo",
        "",
    )
).rstrip()


def test_a_description_printing_pipes_keeps_the_comma_delimiter_and_imports_unaltered(tmp_path: Path) -> None:
    """The one-row file whose description splits into more ``|`` fields than its ``,`` columns still reads."""
    # One row of nine "|" fields outscores two rows of four "," columns on the rectangle score alone.
    assert _PIPED_DESCRIPTION.count("|") >= 8
    source = tmp_path / "extracto.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("Date", "Description", "Amount", "Currency"))
        writer.writerow((f"{_HORIZON}-03-28", _PIPED_DESCRIPTION, "-12.50", "EUR"))

    provider = CsvProvider()
    validation = provider.validate_source(source)
    (row,) = list(provider.ingest(source))

    assert validation.is_valid, validation.warnings
    assert row.raw.description == _PIPED_DESCRIPTION


def test_a_zero_amount_row_is_set_aside_and_named_and_the_statement_reads(tmp_path: Path) -> None:
    """A zero row is not a movement whatever else it leaves blank: named by its row, never refusing the file."""
    source = tmp_path / "extracto.csv"
    source.write_text(
        "Fecha;Concepto;Importe;Moneda\n"
        f"08/04/{_HORIZON};Pago alquiler;-800,00;EUR\n"
        # A balance line with no concepto that moves no money.
        f"09/04/{_HORIZON};;0,00;EUR\n"
        f"10/04/{_HORIZON};Cobro factura;100,00;EUR\n",
        encoding="utf-8",
    )

    provider = CsvProvider()
    rows = list(provider.ingest(source))

    assert [row.raw.description for row in rows] == ["Pago alquiler", "Cobro factura"]
    assert provider.set_aside_rows() == (
        LedgerImportRowFinding(row=3, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.ZERO_AMOUNT),
    )


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("Fecha;Concepto;Importe;Moneda\n", LedgerImportStatementProblem.NO_DATA_ROWS),
        ("Uno;Dos;Tres\na;b;c\n", LedgerImportStatementProblem.COLUMNS_UNRECOGNISED),
    ],
)
def test_a_table_refused_as_a_whole_names_its_problem(
    tmp_path: Path, content: str, problem: LedgerImportStatementProblem
) -> None:
    """A file with no movement to name is refused for a typed problem of the table, never anonymously."""
    source = tmp_path / "extracto.csv"
    source.write_text(content, encoding="utf-8")

    validation = CsvProvider().validate_source(source)

    assert not validation.is_valid
    assert validation.statement_problem is problem
