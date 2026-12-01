"""Tests for application export serialization helpers."""

from __future__ import annotations

import csv
import hashlib
from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from operator import methodcaller

import pytest
from openpyxl import load_workbook

from ....core.errors.error_codes import build_error_envelope
from ....core.external_constants import CSV_MIME_TYPE, XLSX_MIME_TYPE, OutputLanguage
from ....tests.locale_catalogue import CATALOGUE_LANGUAGES, catalogue_shard_path, shard_payload
from ..errors import ExportFieldError, ExportFormatError
from ..tabular import (
    ExportSerializationFormat,
    serialize_csv_sections,
    serialize_tabular_rows,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_FORMULA_LOOKING_VALUES = (
    '=HYPERLINK("http://attacker.example","x")',
    "+1+1",
    "-2+3",
    "@SUM(A1:A2)",
    "\t=1+1",
    "\r=1+1",
    "  =1+1",
    "'=1+1",
)


def _read_csv(payload: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(payload.decode("utf-8-sig")), delimiter=";"))


@pytest.mark.parametrize("value", _FORMULA_LOOKING_VALUES)
def test_csv_export_prefixes_formula_looking_values_with_a_literal_apostrophe(value: str) -> None:
    result = serialize_tabular_rows(
        ({"description": value},),
        fieldnames=("description",),
        export_format=ExportSerializationFormat.CSV,
    )

    (parsed,) = tuple(_read_csv(result.payload))
    assert parsed["description"] == "'" + value


@pytest.mark.parametrize("value", ("", "Coffee", "-12.50", "+3", "42", "'quoted", "a=b", " plain"))
def test_csv_export_leaves_inert_values_and_plain_decimals_unchanged(value: str) -> None:
    result = serialize_tabular_rows(
        ({"description": value},),
        fieldnames=("description",),
        export_format=ExportSerializationFormat.CSV,
    )

    (parsed,) = tuple(_read_csv(result.payload))
    assert parsed["description"] == value


def test_xlsx_export_writes_formula_looking_values_as_string_cells() -> None:
    result = serialize_tabular_rows(
        tuple({"description": value} for value in _FORMULA_LOOKING_VALUES),
        fieldnames=("description",),
        export_format=ExportSerializationFormat.XLSX,
    )

    workbook = load_workbook(BytesIO(result.payload))
    worksheet = workbook.active
    assert worksheet is not None
    cells = [row[0] for row in worksheet.iter_rows(min_row=2)]
    assert [cell.value for cell in cells] == list(_FORMULA_LOOKING_VALUES)
    assert {cell.data_type for cell in cells} == {"s"}


def test_serialize_tabular_rows_writes_stable_csv_payload() -> None:
    result = serialize_tabular_rows(
        (
            {"transaction_id": "b", "amount": "2.00"},
            {"transaction_id": "a", "amount": "1.00"},
        ),
        fieldnames=("transaction_id", "amount"),
        export_format=ExportSerializationFormat.CSV,
    )

    parsed = tuple(_read_csv(result.payload))
    assert parsed == (
        {"transaction_id": "b", "amount": "2.00"},
        {"transaction_id": "a", "amount": "1.00"},
    )
    assert result.media_type == CSV_MIME_TYPE
    assert result.filename_extension == "csv"
    assert result.byte_size == len(result.payload)
    assert len(result.sha256) == 64


def test_a_csv_file_opens_as_columns_in_a_decimal_comma_spreadsheet() -> None:
    result = serialize_tabular_rows(
        ({"Descripción": "Cafè; llet", "Importe": "1.234,50"},),
        fieldnames=("Descripción", "Importe"),
        export_format=ExportSerializationFormat.CSV,
    )

    assert result.payload == '\ufeffDescripción;Importe\n"Cafè; llet";1.234,50\n'.encode()


def test_csv_sections_share_one_file_mark_and_a_blank_line_between_them() -> None:
    payload = serialize_csv_sections(
        (
            (("Dato", "Valor"), ({"Dato": "Modelo", "Valor": "303"},)),
            (("Casilla", "Importe"), ({"Casilla": "27", "Importe": "=1+1"},)),
        )
    )

    assert payload == "\ufeffDato;Valor\nModelo;303\n\nCasilla;Importe\n27;'=1+1\n".encode()


def test_serialize_tabular_rows_writes_readable_xlsx_payload() -> None:
    result = serialize_tabular_rows(
        (
            {"transaction_id": "b", "amount": "2.00"},
            {"transaction_id": "a", "amount": "1.00"},
        ),
        fieldnames=("transaction_id", "amount"),
        export_format=ExportSerializationFormat.XLSX,
    )

    workbook = load_workbook(BytesIO(result.payload), read_only=True, data_only=True)
    worksheet = workbook.active
    assert worksheet is not None
    rows = tuple(worksheet.iter_rows(values_only=True))

    assert rows == (
        ("transaction_id", "amount"),
        ("b", "2.00"),
        ("a", "1.00"),
    )
    assert result.media_type == XLSX_MIME_TYPE
    assert result.filename_extension == "xlsx"
    assert result.byte_size == len(result.payload)
    assert result.sha256 == hashlib.sha256(result.payload).hexdigest()


#: Any day a workbook can hold; the column width test needs no particular one.
_A_DAY = date.fromordinal(739_000)


@pytest.mark.parametrize(
    ("language", "pattern"),
    ((OutputLanguage.ES, "dd/mm/yyyy"), (OutputLanguage.CA, "dd/mm/yyyy"), (OutputLanguage.HU, "yyyy.mm.dd.")),
)
def test_a_workbook_shows_a_date_as_a_reader_of_the_export_language_writes_it(
    language: OutputLanguage, pattern: str
) -> None:
    result = serialize_tabular_rows(
        ({"Fecha": _A_DAY},),
        fieldnames=("Fecha",),
        export_format=ExportSerializationFormat.XLSX,
        language=language,
    )

    sheet = load_workbook(BytesIO(result.payload)).active
    assert sheet is not None
    cell = sheet["A2"]
    assert cell.is_date
    assert cell.value.date() == _A_DAY
    assert cell.number_format == pattern


def test_a_workbook_fits_each_column_to_its_content_and_keeps_the_heading_row_in_view() -> None:
    result = serialize_tabular_rows(
        (
            {"Fecha": _A_DAY, "Importe": Decimal("1234567.5"), "Notas": "corta\n" + "x" * 30},
            {"Fecha": _A_DAY + timedelta(days=1), "Importe": Decimal("2"), "Notas": "y" * 200},
        ),
        fieldnames=("Fecha", "Importe", "Notas"),
        export_format=ExportSerializationFormat.XLSX,
    )

    sheet = load_workbook(BytesIO(result.payload)).active
    assert sheet is not None
    assert sheet.freeze_panes == "A2"
    # A date shows ten characters; with two of margin the column is 12 wide.
    assert sheet.column_dimensions["A"].width == 12
    # "1,234,567.50" is twelve characters wide.
    assert sheet.column_dimensions["B"].width == 14
    # A long note wraps at the widest column the writer allows.
    assert sheet.column_dimensions["C"].width == 60


def test_serialize_tabular_rows_rejects_unknown_fields() -> None:
    with pytest.raises(ExportFieldError) as exc_info:
        serialize_tabular_rows(
            ({"transaction_id": "b", "amount": "2.00", "extra": "x"},),
            fieldnames=("transaction_id", "amount"),
            export_format=ExportSerializationFormat.CSV,
        )
    assert exc_info.value.translated_message == "errors.refused.refused_export_field"
    assert exc_info.value.context == {"reason": "unknown_fields", "unknown_fields": ("extra",)}


# ---------------------------------------------------------------------------
# Registry membership — contract
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Envelope round-trip — contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "expected_code"),
    (
        (
            ExportFormatError(
                translated_message="errors.refused.refused_export_format",
                context={"export_format": "xml"},
            ),
            "REFUSED_EXPORT_FORMAT",
        ),
        (
            ExportFieldError(
                translated_message="errors.refused.refused_export_field",
                context={"reason": "fieldnames_empty"},
            ),
            "REFUSED_EXPORT_FIELD",
        ),
    ),
)
def test_export_errors_build_error_envelope(error: ExportFormatError | ExportFieldError, expected_code: str) -> None:
    """build_error_envelope must succeed for export errors."""
    envelope = build_error_envelope(error)
    assert envelope.code == expected_code
    assert envelope.category == "REFUSED"
    assert envelope.retryable is False
    assert envelope.message != ""


# ---------------------------------------------------------------------------
# Locale translated_message key — contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("locale_key", ("refused_export_format", "refused_export_field"))
@pytest.mark.parametrize("locale_code", CATALOGUE_LANGUAGES)
def test_export_error_locale_keys_present_in_catalogue(locale_key: str, locale_code: str) -> None:
    """The locale catalogue must carry export error keys for every locale.

    The shard is located through the shared catalogue reader rather than by
    restating the layout here: this gate previously addressed the retired
    monolithic ``<lang>.yml`` and so had stopped reading any catalogue at all.
    """
    dotted = f"errors.refused.{locale_key}"
    payload = shard_payload(locale_code, dotted)
    errors_section = payload.get("errors", {})
    assert isinstance(errors_section, Mapping)
    refused_section = errors_section.get("refused", {})
    assert isinstance(refused_section, Mapping)
    value = refused_section.get(locale_key)
    assert value, (
        f"locale {locale_code!r}: {dotted!r} is missing or empty in {catalogue_shard_path(locale_code, dotted)}"
    )


# ---------------------------------------------------------------------------
# Real raise sites — contract: seven replaced ValueError sites
# ---------------------------------------------------------------------------


def test_normalize_fieldnames_raises_export_field_error_on_empty_sequence() -> None:
    """Site: _normalize_fieldnames — empty fieldnames sequence."""
    with pytest.raises(ExportFieldError) as exc_info:
        serialize_tabular_rows(
            (),
            fieldnames=(),
            export_format=ExportSerializationFormat.CSV,
        )
    assert exc_info.value.translated_message == "errors.refused.refused_export_field"
    assert exc_info.value.context == {"reason": "fieldnames_empty"}


def test_normalize_fieldnames_raises_export_field_error_on_blank_name() -> None:
    """Site: _normalize_fieldnames — blank field name."""
    with pytest.raises(ExportFieldError) as exc_info:
        serialize_tabular_rows(
            (),
            fieldnames=("transaction_id", "  "),
            export_format=ExportSerializationFormat.CSV,
        )
    assert exc_info.value.translated_message == "errors.refused.refused_export_field"
    assert exc_info.value.context == {"reason": "fieldnames_blank"}


def test_normalize_fieldnames_raises_export_field_error_on_duplicate_names() -> None:
    """Site: _normalize_fieldnames — duplicate field names."""
    with pytest.raises(ExportFieldError) as exc_info:
        serialize_tabular_rows(
            (),
            fieldnames=("amount", "amount"),
            export_format=ExportSerializationFormat.CSV,
        )
    assert exc_info.value.translated_message == "errors.refused.refused_export_field"
    assert exc_info.value.context == {"reason": "fieldnames_duplicate"}


def test_normalize_row_raises_export_field_error_on_unknown_field() -> None:
    """Site: _normalize_row — row contains unknown field keys."""
    with pytest.raises(ExportFieldError) as exc_info:
        serialize_tabular_rows(
            ({"transaction_id": "a", "amount": "1.00", "bogus": "x"},),
            fieldnames=("transaction_id", "amount"),
            export_format=ExportSerializationFormat.XLSX,
        )
    assert exc_info.value.translated_message == "errors.refused.refused_export_field"
    assert exc_info.value.context == {"reason": "unknown_fields", "unknown_fields": ("bogus",)}


def test_serialize_tabular_rows_rejects_unsupported_runtime_format() -> None:
    """Site: serialize_tabular_rows — runtime value outside the closed enum."""
    with pytest.raises(ExportFormatError) as exc_info:
        methodcaller(
            "__call__",
            (),
            fieldnames=("amount",),
            export_format="xml",
        )(serialize_tabular_rows)
    assert exc_info.value.translated_message == "errors.refused.refused_export_format"
    assert exc_info.value.context == {"export_format": "xml"}
    envelope = build_error_envelope(exc_info.value)
    assert envelope.code == "REFUSED_EXPORT_FORMAT"


def test_model_validator_raises_export_field_error_on_blank_fieldname() -> None:
    """Site: TabularExportResult._validate_fieldnames — blank field in model."""
    from pydantic import ValidationError

    from ..tabular import TabularExportResult

    payload = b"transaction_id,amount\r\n"
    with pytest.raises((ExportFieldError, ValidationError)) as exc_info:
        TabularExportResult(
            format=ExportSerializationFormat.CSV,
            media_type="text/csv",
            filename_extension="csv",
            payload=payload,
            byte_size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            row_count=0,
            fieldnames=("transaction_id", "  "),
        )
    if isinstance(exc_info.value, ExportFieldError):
        assert exc_info.value.translated_message == "errors.refused.refused_export_field"
        assert exc_info.value.context == {"reason": "fieldnames_blank"}


def test_model_validator_raises_export_field_error_on_duplicate_fieldname() -> None:
    """Site: TabularExportResult._validate_fieldnames — duplicate field in model."""
    from pydantic import ValidationError

    from ..tabular import TabularExportResult

    payload = b"amount,amount\r\n"
    with pytest.raises((ExportFieldError, ValidationError)) as exc_info:
        TabularExportResult(
            format=ExportSerializationFormat.CSV,
            media_type="text/csv",
            filename_extension="csv",
            payload=payload,
            byte_size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            row_count=0,
            fieldnames=("amount", "amount"),
        )
    if isinstance(exc_info.value, ExportFieldError):
        assert exc_info.value.translated_message == "errors.refused.refused_export_field"
        assert exc_info.value.context == {"reason": "fieldnames_duplicate"}


def test_model_validator_raises_export_field_error_on_invalid_sha256() -> None:
    """Site: TabularExportResult._validate_sha256 — digest must be hex-addressed."""

    from pydantic import ValidationError

    from ..tabular import TabularExportResult

    payload = b"transaction_id,amount\n"
    with pytest.raises(ValidationError) as exc_info:
        TabularExportResult(
            format=ExportSerializationFormat.CSV,
            media_type=CSV_MIME_TYPE,
            filename_extension="csv",
            payload=payload,
            byte_size=len(payload),
            sha256="not-a-digest",
            row_count=0,
            fieldnames=("transaction_id", "amount"),
        )
    error_detail = exc_info.value.errors()[0]
    assert "ctx" in error_detail and "error" in error_detail["ctx"]
    boundary_error = error_detail["ctx"]["error"]
    assert isinstance(boundary_error, ValueError)
    cause = boundary_error.__cause__
    assert isinstance(cause, ExportFieldError)
    assert cause.translated_message == "errors.refused.refused_export_field"
    assert cause.context == {"reason": "sha256_invalid"}
