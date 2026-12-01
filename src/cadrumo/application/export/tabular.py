"""Serialize tabular rows into :class:`~application.export.tabular.TabularExportResult` payloads.

Rows are rendered through the closed
:class:`~application.export.tabular.ExportSerializationFormat` surface, with
:class:`~application.export.errors.ExportFieldError` and
:class:`~application.export.errors.ExportFormatError` preserving
validation failures as structured application errors.

This module is a pure in-memory serializer. It returns bytes, media type,
extension, field metadata, row count, and SHA-256 digest to the calling
export service; it does not choose paths, write files, emit bucket events,
or mutate canonical storage.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from enum import StrEnum
from io import BytesIO, StringIO
from types import MappingProxyType
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from pydantic import BaseModel, Field, NonNegativeInt, field_validator, model_validator

from ...core.errors.hierarchy import InternalInvariantError, pydantic_validation_boundary
from ...core.external_constants import CSV_MIME_TYPE, JSONL_MIME_TYPE, UTF_8_ENCODING, XLSX_MIME_TYPE
from ...core.hashing import sha256_hex
from ...core.models import STRICT_FROZEN_CONFIG
from ..storage.calc_sheets.number_formats import DATE_FORMAT, XLSX_NUMBER_LOCALE, numeric_format
from ..storage.calc_sheets.spreadsheet_text import is_formula_like
from .errors import ExportFieldError, ExportFormatError

if TYPE_CHECKING:
    from openpyxl.cell.cell import Cell
    from openpyxl.worksheet.worksheet import Worksheet


#: One cell: text, or a figure or a date a workbook keeps as a number or a date.
#: Text formats write a figure in plain decimal marks and a date as ISO text.
type TabularCell = str | Decimal | date


class ExportSerializationFormat(StrEnum):
    """Closed set of backend tabular export serialization formats."""

    CSV = "csv"
    JSONL = "jsonl"
    XLSX = "xlsx"


#: The one declaration of what each serialization format is called on the wire.
#: ``serialize_tabular_rows`` reads it to stamp a result and
#: :meth:`TabularExportResult._metadata_describes_the_payload` reads it to refuse
#: a result whose stamp contradicts its own format, so the producer and the
#: verifier cannot drift apart.
_FORMAT_WIRE_NAMES: Mapping[ExportSerializationFormat, tuple[str, str]] = MappingProxyType(
    {
        ExportSerializationFormat.CSV: (CSV_MIME_TYPE, "csv"),
        ExportSerializationFormat.JSONL: (JSONL_MIME_TYPE, "jsonl"),
        ExportSerializationFormat.XLSX: (XLSX_MIME_TYPE, "xlsx"),
    },
)

_DEFAULT_SHEET_TITLE = "ledger"

_REFUSED_EXPORT_FIELD_MESSAGE = "errors.refused.refused_export_field"
_REFUSED_EXPORT_FORMAT_MESSAGE = "errors.refused.refused_export_format"
_FIELDNAMES_EMPTY_REASON = "fieldnames_empty"
_FIELDNAMES_BLANK_REASON = "fieldnames_blank"
_FIELDNAMES_DUPLICATE_REASON = "fieldnames_duplicate"
_UNKNOWN_FIELDS_REASON = "unknown_fields"
_SHA256_INVALID_REASON = "sha256_invalid"
_BYTE_SIZE_MISMATCH_REASON = "byte_size_mismatch"
_SHA256_MISMATCH_REASON = "sha256_mismatch"
_MEDIA_TYPE_MISMATCH_REASON = "media_type_mismatch"
_EXTENSION_MISMATCH_REASON = "filename_extension_mismatch"
_ROW_COUNT_MISMATCH_REASON = "row_count_mismatch"
_PAYLOAD_DECODE_INVALID_REASON = "payload_decode_invalid"
_JSONL_RECORD_INVALID_REASON = "jsonl_record_invalid"

#: Leading characters a spreadsheet client may read as the start of a formula
#: (``=``, ``+``, ``-``, ``@``) or that some clients strip before doing so.
_SPREADSHEET_FORMULA_TRIGGERS = frozenset("=+-@\t\r")
_SPREADSHEET_LITERAL_PREFIX = "'"
#: A plain signed decimal evaluates to itself, so it stays unprefixed and
#: numeric columns such as amounts remain numbers in the opened sheet.
_PLAIN_DECIMAL = re.compile(r"[+-]?\d+(?:\.\d+)?")


class TabularExportResult(BaseModel):
    """Serialized tabular payload produced by :func:`~application.export.tabular.serialize_tabular_rows`.

    The result carries the raw payload plus operator-facing metadata:
    :class:`~application.export.tabular.ExportSerializationFormat`, media type,
    filename extension, byte count, SHA-256 digest, row count, and normalized
    field names.
    """

    model_config = STRICT_FROZEN_CONFIG

    format: ExportSerializationFormat
    media_type: str = Field(min_length=1)
    filename_extension: str = Field(min_length=1)
    payload: bytes
    byte_size: NonNegativeInt
    sha256: str
    row_count: NonNegativeInt
    fieldnames: tuple[str, ...]

    @field_validator("fieldnames")
    @classmethod
    @pydantic_validation_boundary
    def _validate_fieldnames(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(field.strip() for field in value)
        if any(not field for field in normalized):
            raise _export_field_error(_FIELDNAMES_BLANK_REASON)
        if len(set(normalized)) != len(normalized):
            raise _export_field_error(_FIELDNAMES_DUPLICATE_REASON)
        return normalized

    @field_validator("sha256")
    @classmethod
    @pydantic_validation_boundary
    def _validate_sha256(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
            raise _export_field_error(_SHA256_INVALID_REASON)
        return normalized

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _metadata_describes_the_payload(self) -> TabularExportResult:
        """Refuse a result whose metadata contradicts the bytes it carries.

        Every one of these fields is a pure function of ``payload`` and
        ``format``, so a result that disagrees with its own bytes is not a
        different opinion, it is false. Validating only the digest *shape*
        meant a caller could publish a 29-byte payload as ``byte_size=0``
        under an all-zero digest with JSON metadata for CSV -- and the ledger
        export action anchors exactly these values into a durable
        ``LEDGER_TRANSACTION_EXPORTED`` bucket event, where the lie outlives
        the payload.

        Raises:
            ExportFieldError: A metadata field disagrees with the payload.
        """
        verify_export_metadata(
            payload=self.payload,
            export_format=self.format,
            byte_size=self.byte_size,
            sha256=self.sha256,
            media_type=self.media_type,
            filename_extension=self.filename_extension,
            row_count=self.row_count,
        )
        return self


def serialize_tabular_rows(
    rows: Sequence[Mapping[str, TabularCell]],
    *,
    fieldnames: Sequence[str],
    export_format: ExportSerializationFormat,
    sheet_title: str = _DEFAULT_SHEET_TITLE,
) -> TabularExportResult:
    """Serialize string-keyed rows as deterministic CSV, JSON Lines, or XLSX.

    Field order follows ``fieldnames`` and row order follows ``rows``.
    Text formats coerce values to strings; a workbook keeps a
    :class:`~decimal.Decimal` as a number and a :class:`~datetime.date` as a
    date on the sheet named ``sheet_title``. Missing fields become empty strings,
    and unknown fields raise
    :class:`~application.export.errors.ExportFieldError`. Returns a
    :class:`~application.export.tabular.TabularExportResult` with encoded bytes,
    media type, filename extension, row count, field metadata, and payload
    digest.
    """
    normalized_fields = _normalize_fieldnames(fieldnames)
    normalized_rows = tuple(_normalize_row(row, fieldnames=normalized_fields) for row in rows)
    if export_format is ExportSerializationFormat.CSV:
        payload = _serialize_csv(_text_rows(normalized_rows), fieldnames=normalized_fields)
    elif export_format is ExportSerializationFormat.JSONL:
        payload = _serialize_jsonl(_text_rows(normalized_rows), fieldnames=normalized_fields)
    elif export_format is ExportSerializationFormat.XLSX:
        payload = _serialize_xlsx(normalized_rows, fieldnames=normalized_fields, sheet_title=sheet_title)
    else:
        raise ExportFormatError(
            translated_message=_REFUSED_EXPORT_FORMAT_MESSAGE,
            context={"export_format": str(export_format)},
        )
    media_type, extension = _FORMAT_WIRE_NAMES[export_format]
    return TabularExportResult(
        format=export_format,
        media_type=media_type,
        filename_extension=extension,
        payload=payload,
        byte_size=len(payload),
        sha256=sha256_hex(payload),
        row_count=len(normalized_rows),
        fieldnames=normalized_fields,
    )


def _normalize_fieldnames(fieldnames: Sequence[str]) -> tuple[str, ...]:
    normalized = tuple(field.strip() for field in fieldnames)
    if not normalized:
        raise _export_field_error(_FIELDNAMES_EMPTY_REASON)
    if any(not field for field in normalized):
        raise _export_field_error(_FIELDNAMES_BLANK_REASON)
    if len(set(normalized)) != len(normalized):
        raise _export_field_error(_FIELDNAMES_DUPLICATE_REASON)
    return normalized


def _normalize_row(row: Mapping[str, TabularCell], *, fieldnames: tuple[str, ...]) -> dict[str, TabularCell]:
    unknown = sorted(set(row).difference(fieldnames))
    if unknown:
        raise _export_field_error(_UNKNOWN_FIELDS_REASON, unknown_fields=tuple(unknown))
    return {field: _typed_or_text(row.get(field, "")) for field in fieldnames}


def _typed_or_text(value: object) -> TabularCell:
    return value if isinstance(value, Decimal | date) else str(value)


def _text_rows(rows: tuple[dict[str, TabularCell], ...]) -> tuple[dict[str, str], ...]:
    return tuple({field: _cell_text(value) for field, value in row.items()} for row in rows)


def _cell_text(value: TabularCell) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _export_field_error(reason: str, **context: object) -> ExportFieldError:
    return ExportFieldError(
        translated_message=_REFUSED_EXPORT_FIELD_MESSAGE,
        context={"reason": reason, **context},
    )


def _payload_decode_error(export_format: ExportSerializationFormat) -> ExportFieldError:
    return _export_field_error(_PAYLOAD_DECODE_INVALID_REASON, export_format=export_format.value)


def verify_export_metadata(
    *,
    payload: bytes,
    export_format: ExportSerializationFormat,
    byte_size: int,
    sha256: str,
    media_type: str,
    filename_extension: str,
    row_count: int,
) -> None:
    """Refuse export metadata that contradicts the payload it describes.

    The single check behind every serialized-payload result. Each argument is a
    pure function of ``payload`` and ``export_format``, so a value that
    disagrees with the bytes is false rather than merely different --
    and :class:`~application.ledger.models.LedgerExportResult` redeclares the same
    seven fields independently, which is exactly why the verification lives
    here once instead of at each declaration.

    Raises:
        ExportFieldError: A metadata value disagrees with the payload.
    """
    if byte_size != len(payload):
        raise _export_field_error(_BYTE_SIZE_MISMATCH_REASON)
    if sha256 != sha256_hex(payload):
        raise _export_field_error(_SHA256_MISMATCH_REASON)
    expected_media_type, expected_extension = _FORMAT_WIRE_NAMES[export_format]
    if media_type != expected_media_type:
        raise _export_field_error(_MEDIA_TYPE_MISMATCH_REASON)
    if filename_extension != expected_extension:
        raise _export_field_error(_EXTENSION_MISMATCH_REASON)
    if row_count != _payload_row_count(payload, export_format=export_format):
        raise _export_field_error(_ROW_COUNT_MISMATCH_REASON)


def _payload_row_count(payload: bytes, *, export_format: ExportSerializationFormat) -> int:
    """Return the data-row count the serialized ``payload`` actually carries.

    The inverse of the three serializers, and the reason ``row_count`` can be
    checked rather than trusted. Each branch mirrors exactly what its writer
    emits: CSV and XLSX carry one header row above the data, JSONL carries one
    object per line and no header. CSV is read back through :mod:`csv` rather
    than by counting newlines so a quoted field containing a line break counts
    as the one row it is.
    """
    if export_format is ExportSerializationFormat.CSV:
        return _csv_payload_row_count(payload)
    if export_format is ExportSerializationFormat.JSONL:
        return _jsonl_payload_row_count(payload)
    if export_format is ExportSerializationFormat.XLSX:
        return _xlsx_payload_row_count(payload)
    raise ExportFormatError(
        translated_message=_REFUSED_EXPORT_FORMAT_MESSAGE,
        context={"export_format": str(export_format)},
    )


def _csv_payload_row_count(payload: bytes) -> int:
    """Count parsed CSV records after the serializer's one header record."""
    try:
        rows = tuple(csv.reader(StringIO(payload.decode(UTF_8_ENCODING))))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise _payload_decode_error(ExportSerializationFormat.CSV) from exc
    return max(len(rows) - 1, 0)


def _jsonl_payload_row_count(payload: bytes) -> int:
    """Count nonblank JSON Lines object records, retaining their source line on refusal."""
    try:
        lines = payload.decode(UTF_8_ENCODING).splitlines()
    except UnicodeDecodeError as exc:
        raise _payload_decode_error(ExportSerializationFormat.JSONL) from exc

    row_count = 0
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise _payload_decode_error(ExportSerializationFormat.JSONL) from exc
        if not isinstance(row, dict):
            raise _export_field_error(_JSONL_RECORD_INVALID_REASON, line_number=line_number)
        row_count += 1
    return row_count


def _xlsx_payload_row_count(payload: bytes) -> int:
    """Count active-sheet rows after the serializer's one header record."""
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        workbook = load_workbook(BytesIO(payload), read_only=True)
        try:
            worksheet = workbook.active
            if worksheet is None:
                return 0
            return max((worksheet.max_row or 0) - 1, 0)
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, ValueError) as exc:
        raise _payload_decode_error(ExportSerializationFormat.XLSX) from exc


def spreadsheet_literal(value: str) -> str:
    """Return ``value`` encoded so a spreadsheet client opens it as inert text.

    A value whose first character -- or first non-whitespace character -- could
    start a formula gains one leading apostrophe, the spreadsheet convention for
    literal text. A value that already starts with an apostrophe gains one more
    when its remainder would itself be encoded, which keeps the encoding
    reversible. Plain signed decimals are left untouched.
    """
    if _needs_spreadsheet_literal_prefix(value):
        return _SPREADSHEET_LITERAL_PREFIX + value
    return value


def _needs_spreadsheet_literal_prefix(value: str) -> bool:
    if value.startswith(_SPREADSHEET_LITERAL_PREFIX):
        return _needs_spreadsheet_literal_prefix(value[1:])
    if not value or _PLAIN_DECIMAL.fullmatch(value):
        return False
    if value[0] in _SPREADSHEET_FORMULA_TRIGGERS:
        return True
    unindented = value.lstrip()
    return unindented != value and bool(unindented) and unindented[0] in _SPREADSHEET_FORMULA_TRIGGERS


def _serialize_csv(rows: tuple[dict[str, str], ...], *, fieldnames: tuple[str, ...]) -> bytes:
    """Serialize rows as CSV with every value passed through :func:`spreadsheet_literal`.

    CSV carries no cell types, so quoting alone leaves a formula-looking value
    live in the client that opens the file.
    """
    buffer = StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows({field: spreadsheet_literal(value) for field, value in row.items()} for row in rows)
    return buffer.getvalue().encode(UTF_8_ENCODING)


def _serialize_jsonl(rows: tuple[dict[str, str], ...], *, fieldnames: tuple[str, ...]) -> bytes:
    del fieldnames
    text = "".join(json.dumps(row, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n" for row in rows)
    return text.encode(UTF_8_ENCODING)


def _xlsx_string_cell(worksheet: Worksheet, *, row: int, column: int, value: str) -> Cell:
    from openpyxl.cell.cell import Cell

    cell = Cell(worksheet, row=row, column=column, value=value)
    # Assigning the value infers a formula from a leading "="; caller text never is one.
    cell.data_type = "s"
    # The text stays as written; the quote prefix keeps a spreadsheet from
    # reading it as a formula when the person edits the cell.
    if is_formula_like(value):
        cell.quotePrefix = True
    return cell


def _money_pattern() -> str:
    """The shared money pattern, without a currency mark: the row names its currency in words."""
    selected = numeric_format("money", currency=None)
    if selected is None:
        raise InternalInvariantError("the shared number formats name no money pattern")
    return selected[1]


def _xlsx_cell(worksheet: Worksheet, *, row: int, column: int, value: TabularCell) -> Cell:
    if isinstance(value, str):
        return _xlsx_string_cell(worksheet, row=row, column=column, value=value)
    from openpyxl.cell.cell import Cell

    cell = Cell(worksheet, row=row, column=column, value=value)
    if isinstance(value, Decimal):
        cell.number_format = XLSX_NUMBER_LOCALE + _money_pattern()
    else:
        cell.number_format = DATE_FORMAT
    return cell


def _serialize_xlsx(
    rows: tuple[dict[str, TabularCell], ...], *, fieldnames: tuple[str, ...], sheet_title: str
) -> bytes:
    """Serialize rows into a single-worksheet XLSX workbook (header + data rows).

    Text is typed as a string cell so caller text is never inferred to be a
    formula; a figure is a number cell and a date a date cell, so the reader's
    spreadsheet sums and sorts them;
    the workbook re-reads through
    :class:`~adapters.inbound.financial.providers.xlsx.XlsxProvider`,
    which shares the CSV bank-layout catalogue.
    """
    from openpyxl import Workbook

    workbook = Workbook()
    worksheet = workbook.active
    if worksheet is None:
        raise ExportFormatError("a fresh workbook carries no active worksheet to write the ledger into")
    worksheet.title = sheet_title
    records: tuple[list[TabularCell], ...] = (
        list(fieldnames),
        *([row.get(field, "") for field in fieldnames] for row in rows),
    )
    for row_index, record in enumerate(records, start=1):
        worksheet.append(
            [
                _xlsx_cell(worksheet, row=row_index, column=column_index, value=value)
                for column_index, value in enumerate(record, start=1)
            ],
        )
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
