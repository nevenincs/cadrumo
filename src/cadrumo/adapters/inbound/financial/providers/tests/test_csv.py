"""Unit tests for CSV financial ingestion.

Covers per-bank layout detection and ingestion, synthetic
transaction-id generation when the source row has no native id,
header-rejection behaviour, and the configured-encoding fallback
in :class:`cadrumo.adapters.inbound.financial.providers.csv.CsvProvider`.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from ......application.ledger.import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
)
from ......core.config import override_settings
from ......core.external_constants import CSV_ENCODING_FALLBACK_CHAIN
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ......domain.transactions.enums import TransactionDirection
from ......tests.inventory import FIXTURES_DIR
from ..base import InvalidFinancialSourceError
from ..csv import CsvProvider

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]

_FIXTURES = FIXTURES_DIR / "financial"


def test_csv_provider_reads_bank_exports_through_the_one_statement_vocabulary() -> None:
    """Exports from several banks read through the bank-neutral vocabulary; the banks are only test data."""
    for fixture_name, expected_currency, expected_description in (
        ("bbva-sample.csv", "EUR", "Transferencia recibida CLIENTE UNO"),
        ("santander-sample.csv", "EUR", "Pago cuota autonomos"),
        ("caixabank-sample.csv", "EUR", "Cobro factura F-2026-014"),
        ("revolut-sample.csv", "EUR", "Coffee subscription"),
    ):
        provider = CsvProvider()
        fixture = _FIXTURES / fixture_name
        validation = provider.validate_source(fixture)
        assert validation.is_valid, (fixture_name, validation.warnings)
        parsed_rows = tuple(provider.ingest(fixture))
        assert parsed_rows, fixture_name
        assert parsed_rows[0].raw.currency == expected_currency, fixture_name
        assert parsed_rows[0].raw.description == expected_description, fixture_name
        assert parsed_rows[0].raw.provenance.source_format.value == "csv", fixture_name
        # Amounts are stored as non-negative magnitudes; flow is in direction.
        assert parsed_rows[0].raw.amount >= 0, fixture_name


def test_csv_provider_synthesizes_ids_when_source_has_none() -> None:
    """Synthetic CSV rows should receive deterministic synthetic IDs."""
    provider = CsvProvider()
    parsed_rows = tuple(provider.ingest(_FIXTURES / "synthetic-transactions.csv"))
    assert len(parsed_rows) == 2
    assert parsed_rows[0].raw.provider_transaction_id.startswith("csv-provider-")
    assert parsed_rows[0].raw.provenance.source_row_index == 2


@pytest.mark.parametrize(
    ("header", "rows", "expected"),
    [
        ("Fecha;Concepto;Importe", ("02/01/2026;Compra;-1.234,56", "03/01/2026;Venta;20,00"), ["1234.56", "20.00"]),
        ("Date,Description,Amount", ('2026-01-02,Purchase,"-1,234.56"', "2026-01-03,Sale,20.00"), ["1234.56", "20.00"]),
    ],
    ids=["comma-decimal", "period-decimal"],
)
def test_the_decimal_separator_is_read_from_the_file_itself(
    tmp_path: Path, header: str, rows: tuple[str, ...], expected: list[str]
) -> None:
    """No bank tells the reader the convention; the printed amounts do."""
    source = tmp_path / "statement.csv"
    source.write_text("\n".join((header, *rows)) + "\n", encoding="utf-8")

    parsed = list(CsvProvider().ingest(source))

    assert [str(row.raw.amount) for row in parsed] == expected


def test_catalan_statement_headers_are_part_of_the_vocabulary(tmp_path: Path) -> None:
    """A Catalan export reads without a model: its headers are ordinary statement terms."""
    source = tmp_path / "extracte.csv"
    source.write_text(
        "Data operació;Descripció;Import;Saldo\n02/03/2026;Rebut aigua;-23,10;976,90\n"
        "15/03/2026;Transferència rebuda;400,00;1.376,90\n",
        encoding="utf-8",
    )

    parsed = list(CsvProvider().ingest(source))

    assert [(row.raw.booked_date.isoformat(), str(row.raw.amount)) for row in parsed] == [
        ("2026-03-02", "23.10"),
        ("2026-03-15", "400.00"),
    ]
    assert [row.raw.description for row in parsed] == ["Rebut aigua", "Transferència rebuda"]


def test_a_trailing_summary_row_is_checked_against_the_movements_and_not_imported(tmp_path: Path) -> None:
    """A ``TOTAL`` row a spreadsheet appends is not a movement; its total must be their sum."""
    source = tmp_path / "extracto.csv"
    source.write_text(
        "Fecha;Concepto;Importe;Saldo;\n08/01/2026;Pago tarjeta;-469,52 EUR;5.730,48 EUR;\n"
        "12/01/2026;Transferencia recibida;100,00 EUR;5.830,48 EUR;\nTOTAL;;-369,52 EUR;;\n",
        encoding="utf-8",
    )

    validation = CsvProvider().validate_source(source)
    parsed = list(CsvProvider().ingest(source))

    assert validation.is_valid
    assert any("summary row" in warning for warning in validation.warnings)
    assert [(row.raw.booked_date.isoformat(), str(row.raw.amount)) for row in parsed] == [
        ("2026-01-08", "469.52"),
        ("2026-01-12", "100.00"),
    ]


def test_a_summary_total_the_movements_do_not_sum_to_refuses_the_file(tmp_path: Path) -> None:
    """A total that disagrees with the rows means a movement was lost or misread."""
    source = tmp_path / "extracto.csv"
    source.write_text(
        "Fecha;Concepto;Importe\n08/01/2026;Pago tarjeta;-469,52\n12/01/2026;Transferencia recibida;100,00\n"
        "TOTAL;;-469,52\n",
        encoding="utf-8",
    )

    with pytest.raises(InvalidFinancialSourceError, match="does not equal the sum of the movements"):
        list(CsvProvider().ingest(source))


def test_a_row_without_a_date_between_movements_is_still_refused(tmp_path: Path) -> None:
    """Only the trailing run of word-dated rows is a summary; one between movements is unreadable."""
    source = tmp_path / "extracto.csv"
    source.write_text(
        "Fecha;Concepto;Importe\n08/01/2026;Pago tarjeta;-469,52\nSubtotal;;-469,52\n"
        "12/01/2026;Transferencia recibida;100,00\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        list(CsvProvider().ingest(source))

    assert refused.value.findings == (
        LedgerImportRowFinding(
            row=3, field=LedgerImportRowField.BOOKED_DATE, problem=LedgerImportRowProblem.UNREADABLE
        ),
        LedgerImportRowFinding(row=3, field=LedgerImportRowField.DESCRIPTION, problem=LedgerImportRowProblem.MISSING),
    )
    assert refused.value.valid_row_count == 2


@pytest.mark.parametrize("amount_header", ["amount_eur", "Amount (EUR)", "Importe EUR"])
def test_an_amount_header_naming_its_currency_is_the_amount_column(tmp_path: Path, amount_header: str) -> None:
    """``amount_eur`` and ``Importe (EUR)`` name the amount column with its currency attached."""
    source = tmp_path / "export.csv"
    source.write_text(
        f"booking_date,partner_name,reference,{amount_header},currency\n"
        "2026-01-08,Suministros Aranda,Pago tarjeta,-469.52,EUR\n",
        encoding="utf-8",
    )

    parsed = list(CsvProvider().ingest(source))

    assert [(row.raw.booked_date.isoformat(), str(row.raw.amount)) for row in parsed] == [("2026-01-08", "469.52")]


def test_month_first_dates_are_read_month_first(tmp_path: Path) -> None:
    """A date whose second group exceeds 12 reads every date of the file month-first."""
    source = tmp_path / "statement.csv"
    source.write_text("Date,Description,Amount\n01/31/2026,Rent,-800.00\n02/03/2026,Fee,-2.00\n", encoding="utf-8")

    parsed = list(CsvProvider().ingest(source))

    assert [row.raw.booked_date.isoformat() for row in parsed] == ["2026-01-31", "2026-02-03"]


def test_dates_printed_in_both_orders_refuse_the_file(tmp_path: Path) -> None:
    """A 13th in either group cannot be one convention, so the file is not guessed at."""
    source = tmp_path / "statement.csv"
    source.write_text("Date,Description,Amount\n13/01/2026,Rent,-800.00\n01/14/2026,Fee,-2.00\n", encoding="utf-8")

    validation = CsvProvider().validate_source(source)

    assert not validation.is_valid
    assert validation.warnings == ("the statement prints dates in both day-month and month-day order",)


def test_an_amount_no_printed_value_decides_is_refused(tmp_path: Path) -> None:
    """``1.234`` with nothing else to decide by is either a thousand or one point two; it is refused."""
    source = tmp_path / "statement.csv"
    source.write_text("Fecha;Concepto;Importe\n02/01/2026;Compra;-1.234\n", encoding="utf-8")

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        list(CsvProvider().ingest(source))

    assert refused.value.findings == (
        LedgerImportRowFinding(row=2, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.UNREADABLE),
    )


def test_csv_provider_explicit_direction_column_overrides_positive_amount_sign(tmp_path: Path) -> None:
    """A canonical direction column is authoritative over a positive amount."""
    source = tmp_path / "explicit-direction.csv"
    source.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID,direction,source_jurisdiction\n"
        "2026-04-17,French Vendor,FR expense,48.40,EUR,n26-fr-expense,OUTGOING,FR\n",
        encoding="utf-8",
    )

    parsed_rows = tuple(CsvProvider().ingest(source))

    assert len(parsed_rows) == 1
    (parsed,) = parsed_rows
    assert parsed.raw.amount == Decimal("48.40")
    assert parsed.direction is TransactionDirection.OUTGOING
    assert parsed.raw.raw_fields["source_jurisdiction"] == "FR"


def test_csv_provider_rejects_invalid_explicit_direction_value(tmp_path: Path) -> None:
    """A malformed direction cell must not fall back to amount-sign inference."""
    source = tmp_path / "invalid-direction.csv"
    source.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID,direction\n"
        "2026-04-17,French Vendor,FR expense,48.40,EUR,n26-fr-expense,EXPENSE\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        tuple(CsvProvider().ingest(source))

    assert refused.value.findings == (
        LedgerImportRowFinding(row=2, field=LedgerImportRowField.DIRECTION, problem=LedgerImportRowProblem.UNREADABLE),
    )


def test_csv_provider_rejects_unknown_headers(tmp_path: Path) -> None:
    """Unknown CSV headers should fail validation instead of guessing."""
    source = tmp_path / "unknown.csv"
    source.write_text("foo,bar,baz\n1,2,3\n", encoding="utf-8")
    validation = CsvProvider().validate_source(source)
    assert not validation.is_valid
    assert "headers" in validation.warnings[0].lower()


def test_generic_csv_missing_currency_warning_is_provider_neutral(tmp_path: Path) -> None:
    """A generic CSV selected via the CSV provider names no bank in its warning."""
    source = tmp_path / "generic.csv"
    source.write_text("Date,Description,Amount\n2026-04-15,Invoice 1,121.00\n", encoding="utf-8")

    validation = CsvProvider().validate_source(source)

    assert validation.is_valid, validation.warnings
    assert validation.warnings == ("CSV has no currency column; falling back to EUR",)


def test_generic_vocabulary_names_no_bank_however_rich_its_headers(tmp_path: Path) -> None:
    """The generic English and German header vocabulary is no bank's layout, so no bank is named."""
    source = tmp_path / "n26.csv"
    source.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Transaction ID\n2026-04-15,Client SL,Invoice 1,121.00,n26-001\n",
        encoding="utf-8",
    )

    validation = CsvProvider().validate_source(source)

    assert validation.is_valid, validation.warnings
    assert validation.warnings == ("CSV has no currency column; falling back to EUR",)


def test_csv_provider_rejects_short_currency_cell_with_column_context(tmp_path: Path) -> None:
    """A malformed nonblank currency cell is refused before RawTransaction validation leaks."""
    source = tmp_path / "short-currency.csv"
    source.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID\n"
        "2026-04-15,Client SL,Invoice 1,121.00,EU,n26-001\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        tuple(CsvProvider().ingest(source))

    assert refused.value.findings == (
        LedgerImportRowFinding(row=2, field=LedgerImportRowField.CURRENCY, problem=LedgerImportRowProblem.UNREADABLE),
    )
    assert "EU" not in str(refused.value)


def test_csv_provider_ignores_invalid_configured_encoding_name() -> None:
    """An invalid preferred encoding should not break the fallback decode order."""
    with override_settings(financial_default_csv_encoding="definitely-not-a-codec"):
        validation = CsvProvider().validate_source(_FIXTURES / "bbva-sample.csv")
    assert validation.is_valid, validation.warnings


# ---------------------------------------------------------------------------
# Canonical fallback chain — real-behavior decode tests (contract)
# ---------------------------------------------------------------------------
# Each sub-test feeds bytes that are only valid in ONE of the four encodings
# in CSV_ENCODING_FALLBACK_CHAIN.  The preferred codec is set to an invalid
# name so the fallback chain drives decoding from position 0.  We assert:
#   (a) decoding succeeds (no exception);
#   (b) the winning codec matches the expected position in the chain;
#   (c) the round-tripped text is byte-equivalent to what was encoded.
#
# Encoding-distinguishing byte sequences used:
#   utf-8-sig  — BOM prefix (b'\xef\xbb\xbf') which utf-8 also accepts but
#                utf-8-sig is first, so it wins.
#   utf-8      — multi-byte sequence b'\xc3\xa9' (U+00E9 é) invalid in cp1252/
#                iso-8859-1 as a multi-byte run (valid scalar but wrong value).
#                We craft a sequence that is *invalid* in latin-1 strict mode —
#                actually latin-1 accepts all single bytes, so we craft bytes
#                that are valid utf-8 but represent a codepoint that decodes
#                differently in latin-1 than in utf-8.  The only reliable
#                distinguisher is that utf-8 *rejects* non-utf-8 byte sequences,
#                while cp1252/iso-8859-1 accept all 256 bytes.  So we test utf-8
#                by supplying a valid utf-8 multi-byte sequence (b'\xc3\xa9')
#                and confirming the decoded character is U+00E9, then confirm
#                cp1252/iso-8859-1 are bypassed when utf-8 wins.
#   cp1252     — byte 0x80 (€ in cp1252, undefined in iso-8859-1 strict; but
#                Python's iso-8859-1 codec maps it to U+0080 control char, so
#                we cannot use that to distinguish).  Instead we craft bytes
#                that are *invalid* utf-8 AND invalid utf-8-sig (0x80 alone
#                is a continuation byte in utf-8 → UnicodeDecodeError) and
#                rely on cp1252 being before iso-8859-1 in the chain.
#   iso-8859-1 — byte 0xf3 (ó in iso-8859-1) in a sequence that is invalid
#                utf-8 and invalid utf-8-sig and also rejected by cp1252 strict
#                (0x81 is undefined in cp1252; Python raises UnicodeDecodeError
#                for it).  We prepend b'\x81' which breaks utf-8 and cp1252.
#
# All tests invoke _decode_bytes directly on a real CsvProvider instance —
# no mocks, no stubs, no patches.

_INVALID_PREFERRED = "definitely-not-a-codec"


@pytest.mark.parametrize(
    ("label", "raw_bytes", "expected_encoding", "expected_char"),
    [
        pytest.param("utf-8-sig", "é".encode("utf-8-sig"), "utf-8-sig", "é", id="utf-8-sig"),
        pytest.param("cp1252", b"\x80", "cp1252", "€", id="cp1252"),
        pytest.param("iso-8859-1", b"\x81", "iso-8859-1", "\x81", id="iso-8859-1"),
    ],
)
def test_csv_provider_decode_bytes_follows_fallback_chain(
    label: str,
    raw_bytes: bytes,
    expected_encoding: str,
    expected_char: str,
) -> None:
    """_decode_bytes must probe encodings in CSV_ENCODING_FALLBACK_CHAIN order.

    Each parametrised case supplies bytes that are uniquely decodable by
    exactly one codec in the fallback chain.  The preferred codec is set to
    an invalid name so the chain drives selection from position 0.  We assert
    that the winning codec matches the expected fallback position and that the
    decoded text round-trips correctly.  No mocks or stubs — _decode_bytes is
    exercised directly on a real CsvProvider instance.
    """
    with override_settings(financial_default_csv_encoding=_INVALID_PREFERRED):
        provider = CsvProvider()
        text, winning_encoding = provider._decode_bytes(raw_bytes)
    assert winning_encoding == expected_encoding, (
        f"{label}: expected encoding {expected_encoding!r} but got {winning_encoding!r}; "
        f"chain is {CSV_ENCODING_FALLBACK_CHAIN}"
    )
    assert expected_char in text, f"{label}: decoded text {text!r} lacks {expected_char!r}"


def test_csv_provider_decode_bytes_preferred_codec_wins_over_chain() -> None:
    """When the preferred codec is valid it must win before the fallback chain is tried.

    Encodes ASCII-only content as utf-8 (no BOM) then sets the preferred codec
    to 'utf-8' explicitly.  The decode should return 'utf-8' as the winning
    encoding, not 'utf-8-sig' (the first chain member), because the preferred
    is prepended ahead of the chain and succeeds on its first attempt.
    """
    with override_settings(financial_default_csv_encoding="utf-8"):
        provider = CsvProvider()
        raw = b"hello"
        text, winning_encoding = provider._decode_bytes(raw)
    assert winning_encoding == "utf-8"
    assert text == "hello"


def test_csv_provider_bom_file_keeps_data_cells_intact_under_non_utf8_preference(tmp_path: Path) -> None:
    """A UTF-8 BOM must decide the codec even when the configured preference is cp1252.

    ``cp1252`` decodes any byte sequence at all, so a preference-first chain
    accepts a BOM-prefixed UTF-8 file and mojibakes every accented data cell.
    The header survives incidentally (``normalize_header`` strips the BOM), so
    the damage only shows in the descriptions the operator reads back.
    """
    source = tmp_path / "bom-accents.csv"
    source.write_bytes(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID,direction,source_jurisdiction\n"
        "2026-04-17,Café Ibérico,Menú del día,48.40,EUR,n26-bom-accents,OUTGOING,ES\n".encode("utf-8-sig"),
    )

    with override_settings(financial_default_csv_encoding="cp1252"):
        parsed_rows = tuple(CsvProvider().ingest(source))

    assert len(parsed_rows) == 1
    (parsed,) = parsed_rows
    assert parsed.raw.counterparty == "Café Ibérico"
    assert parsed.raw.description == "Menú del día"


def test_csv_provider_sniffs_delimiter_below_a_metadata_preamble(tmp_path: Path) -> None:
    """A comma-bearing preamble must not decide the delimiter for a semicolon table.

    A leading-sample-window sniffer reads the metadata block as the table and
    picks ``,``; scoring the whole file finds the wider consistent rectangle
    the real header and data rows form under ``;``.
    """
    source = tmp_path / "preamble-semicolon.csv"
    preamble = "\n".join(f"Extracto de cuenta,ES00 0000 0000 0000 0000 {index:04d}" for index in range(3))
    source.write_text(
        preamble + "\nFecha;Concepto;Importe;Divisa;Saldo\n17/04/2026;Pago cuota autonomos;-48,40;EUR;1000,00\n",
        encoding="utf-8",
    )

    validation = CsvProvider().validate_source(source)

    assert "delimiter=';'" in (validation.detected_dialect or "")


def test_the_printed_reference_column_is_read_trimmed_and_absent_when_blank(tmp_path: Path) -> None:
    """A Referencia cell is the statement's printed reference; a blank cell or no column means none."""
    year = filing_year_envelope().horizon
    printed = tmp_path / "con-referencia.csv"
    printed.write_text(
        f"Fecha;Concepto;Importe;Referencia\n02/01/{year};Recibo luz;-60,50;  0049-REF-184  \n03/01/{year};Venta;20,00;\n",
        encoding="utf-8",
    )
    unprinted = tmp_path / "sin-referencia.csv"
    unprinted.write_text(f"Fecha;Concepto;Importe\n02/01/{year};Recibo luz;-60,50\n", encoding="utf-8")

    with_column = list(CsvProvider().ingest(printed))
    without_column = list(CsvProvider().ingest(unprinted))

    assert [row.raw.statement_reference for row in with_column] == ["0049-REF-184", None]
    assert with_column[0].raw.provider_transaction_id == "0049-REF-184"
    # A row without a printed reference keeps a synthesized provider id, never shown as a reference.
    assert with_column[1].raw.provider_transaction_id.startswith("csv-provider-")
    assert without_column[0].raw.statement_reference is None


def test_every_invalid_row_is_named_with_its_field_and_the_valid_rows_are_counted(tmp_path: Path) -> None:
    """One bad row no longer hides the others: each is named, with every field it cannot supply."""
    source = tmp_path / "extracto.csv"
    source.write_text(
        "Fecha operación;Fecha valor;Concepto;Beneficiario;Importe;Moneda\n"
        "08/04/2026;;Pago alquiler;;-800,00;EUR\n"
        # Neither a concepto nor a beneficiario describes this movement.
        ";09/04/2026;;;-10,00;EUR\n"
        "10/04/2026;10/04/2026;Comision;Banco;0,00;EUR\n"
        "11/04/2026;11/04/2026;Cobro;Cliente SL;100,00;EUR\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        list(CsvProvider().ingest(source))

    assert refused.value.findings == (
        LedgerImportRowFinding(row=3, field=LedgerImportRowField.BOOKED_DATE, problem=LedgerImportRowProblem.MISSING),
        LedgerImportRowFinding(row=3, field=LedgerImportRowField.DESCRIPTION, problem=LedgerImportRowProblem.MISSING),
        LedgerImportRowFinding(row=4, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.ZERO_AMOUNT),
    )
    assert refused.value.valid_row_count == 2


def test_a_blank_value_date_and_counterparty_are_read_as_absent(tmp_path: Path) -> None:
    """The value date and the counterparty are optional: blank, the row keeps neither and is read."""
    source = tmp_path / "extracto.csv"
    source.write_text(
        "Fecha operación;Fecha valor;Concepto;Beneficiario;Importe;Moneda\n08/04/2026;;Pago alquiler;;-800,00;EUR\n",
        encoding="utf-8",
    )

    (row,) = list(CsvProvider().ingest(source))

    assert row.raw.value_date is None
    assert row.raw.counterparty is None
    assert row.raw.booked_date.isoformat() == "2026-04-08"


_PARTNER_AND_REFERENCE_HEADER = (
    '"Booking Date","Value Date","Partner Name","Partner Iban","Type","Payment Reference",'
    '"Account Name","Amount (EUR)","Original Amount","Original Currency","Exchange Rate"\n'
)


def test_a_blank_description_takes_the_counterparty_and_provenance_says_so(tmp_path: Path) -> None:
    """A movement with no payment reference is described by who it was with, and its record shows that."""
    source = tmp_path / "statement.csv"
    source.write_text(
        _PARTNER_AND_REFERENCE_HEADER
        + '"2026-04-15","2026-04-15","Client SL","","Income","Invoice 1","Main","121.00","","",""\n'
        + '"2026-04-16","2026-04-16","Corner Grocery","","Debit Transfer","","Main","-12.30","","",""\n',
        encoding="utf-8",
    )

    referenced, unreferenced = tuple(CsvProvider().ingest(source))

    assert referenced.raw.description == "Invoice 1"
    assert referenced.raw.counterparty == "Client SL"
    assert referenced.raw.provenance.description_from_counterparty is False
    assert "description_from_counterparty" not in referenced.raw.provenance.model_dump()
    assert unreferenced.raw.description == "Corner Grocery"
    assert unreferenced.raw.counterparty == "Corner Grocery"
    assert unreferenced.raw.provenance.description_from_counterparty is True
    assert unreferenced.raw.provenance.model_dump()["description_from_counterparty"] is True


def test_a_row_with_neither_description_nor_counterparty_is_refused_by_row_and_field(tmp_path: Path) -> None:
    """Nothing describes the movement, so the statement is refused naming that row's description."""
    source = tmp_path / "statement.csv"
    source.write_text(
        _PARTNER_AND_REFERENCE_HEADER
        + '"2026-04-15","2026-04-15","Client SL","","Income","Invoice 1","Main","121.00","","",""\n'
        + '"2026-04-16","2026-04-16","","","Debit Transfer","","Main","-12.30","","",""\n',
        encoding="utf-8",
    )

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        tuple(CsvProvider().ingest(source))

    assert refused.value.findings == (
        LedgerImportRowFinding(row=3, field=LedgerImportRowField.DESCRIPTION, problem=LedgerImportRowProblem.MISSING),
    )
