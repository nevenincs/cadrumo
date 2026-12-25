"""CSV financial provider over one bank-neutral statement header vocabulary.

Provides :class:`CsvProvider`, an implementation of
:class:`~adapters.inbound.financial.providers.base.FinancialProvider`
that ingests bank CSV exports whose header row names its columns in the
statement vocabulary of :data:`STATEMENT_COLUMNS`: booking and value dates,
amount, currency, description, counterparty and reference, in Spanish,
Catalan, English and German. No bank is named and no bank's layout is assumed; each file's date
order and decimal separator are inferred from its own printed values. An
export whose headers fall outside the vocabulary is left to the column-role
mapping lane, which reads any layout.

Successful rows become :class:`~adapters.inbound.financial.providers.base.ParsedLedgerRow`
objects: the stored :class:`~domain.transactions.raw_transaction.RawTransaction` carries
an absolute amount and provenance, while
:class:`~domain.transactions.enums.TransactionDirection` records the source flow.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from itertools import islice
from pathlib import Path
from typing import override

from pydantic import BaseModel

from .....application.ledger.import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerImportStatementProblem,
)
from .....application.ledger.invoice_label_vocabulary import CURRENCY_CODES
from .....core.decimal.grammar import DecimalSeparatorValue
from .....core.errors.error_codes import resolve_error_message
from .....core.errors.hierarchy import CoreValidationError
from .....core.logging import get_logger
from .....core.models import STRICT_FROZEN_CONFIG
from .....core.parsing.codes import normalise_iso_4217_currency
from .....core.tabular import (
    CANDIDATE_DELIMITERS,
    TabularSourceError,
    decode_tabular_bytes,
    score_delimiter,
)
from .....domain.transactions.enums import TransactionDirection
from .....domain.transactions.raw_transaction import SourceFormat
from .base import (
    UNREADABLE_TABLE_REFUSAL,
    FinancialProvider,
    FinancialValidationError,
    InvalidFinancialSourceError,
    ParsedLedgerRow,
    ProviderValidation,
    archive_cell_text,
    build_raw_transaction,
    canonical_valid_iban,
    default_currency,
    describe_dialect,
    infer_day_first,
    infer_decimal_separator,
    normalize_header,
    parse_date_value,
    parse_statement_amount,
    row_description,
    synthesize_transaction_id,
)

_logger = get_logger(__name__)


class CsvColumnMap(BaseModel):
    """Alias sets for the bank-neutral statement header vocabulary.

    Each tuple lists the lower-cased header strings the parser will
    treat as equivalent for the corresponding logical column. The
    :func:`layout_score` helper scores a candidate header row by the
    number of these aliases it satisfies.

    Attributes:
        booked_date: Aliases for the posting date column.
        value_date: Aliases for the value date column.
        operation_date: Aliases for a column that states the tax devengo date.
        amount: Aliases for the signed amount column.
        currency: Aliases for the optional currency column.
        description: Aliases for the free-form description column.
        counterparty: Aliases for the optional counterparty column.
        external_id: Aliases for the optional external transaction id.
    """

    model_config = STRICT_FROZEN_CONFIG

    booked_date: tuple[str, ...]
    value_date: tuple[str, ...] = ()
    operation_date: tuple[str, ...] = ()
    amount: tuple[str, ...]
    direction: tuple[str, ...] = ("direction",)
    currency: tuple[str, ...] = ()
    description: tuple[str, ...]
    counterparty: tuple[str, ...] = ()
    external_id: tuple[str, ...] = ()


#: A header closing with a currency code, bare or bracketed, once normalized.
_ISO_4217_HEADER_SUFFIX = r"^(.+?) \(?([a-z]{3})\)?$"
_CURRENCY_SUFFIX_RE = re.compile(_ISO_4217_HEADER_SUFFIX)

_MINIMUM_HEADER_SCORE = 3
_HEADER_SEARCH_ROWS = 10
"""How many statement columns a row must name before it counts as the header."""

STATEMENT_COLUMNS = CsvColumnMap(
    booked_date=(
        "fecha operación",
        "fecha operacion",
        "fecha movimiento",
        "data operació",
        "data operacio",
        "data moviment",
        "fecha",
        "data",
        "completed date",
        "booking date",
        "transaction date",
        "date",
        "datum",
    ),
    value_date=("fecha valor", "data valor", "value date", "started date", "valuta", "wertstellung"),
    # "fecha operacion" above is when the bank recorded the movement, so it stays
    # a booking date: only a header naming the devengo itself is taken as one.
    operation_date=("fecha de devengo", "fecha devengo", "data de meritacio", "data de meritació", "tax point date"),
    amount=("importe", "importe euros", "import", "amount", "betrag"),
    currency=("moneda", "divisa", "currency", "wahrung", "waehrung"),
    description=(
        "concepto",
        "concepte",
        "descripción",
        "descripcion",
        "descripció",
        "descripcio",
        "movimiento",
        "moviment",
        "description",
        "payment reference",
        "verwendungszweck",
        "reference",
        "transaction type",
    ),
    counterparty=(
        "beneficiario",
        "beneficiari",
        "ordenante",
        "ordenant",
        "contraparte",
        "contrapartida",
        "payee",
        "counterparty",
        "partner name",
        "empfanger",
        "empfaenger",
    ),
    external_id=(
        "referencia",
        "referència",
        "referencia operación",
        "referencia operacion",
        "id operación",
        "id operacion",
        "número de referencia",
        "numero de referencia",
        "transaction id",
        "reference id",
        "id",
    ),
)
"""The statement header vocabulary, most specific alias first within each column.

Bank-neutral by construction: every alias is an ordinary statement column name
in Spanish, Catalan, English or German, never one bank's private label. Within a column
the order decides which header wins when a file prints several, so a booking
date outranks a plain date and a completion date outranks a start date.
"""


@dataclass(frozen=True, slots=True)
class StatementConventions:
    """How one statement prints its dates and amounts, inferred from the statement itself.

    Attributes:
        day_first: Whether numeric dates read day before month.
        decimal_separator: The decimal separator the printed amounts prove, or
            ``None`` when no amount proves either; an amount that is then
            ambiguous is refused.
        mixed_decimal_separators: Whether some amounts prove the other
            separator, so ``decimal_separator`` is only the majority's.
    """

    day_first: bool
    decimal_separator: DecimalSeparatorValue | None
    mixed_decimal_separators: bool

    @property
    def separator_of_a_mixed_statement(self) -> DecimalSeparatorValue | None:
        """The separator every amount is read with, only when the statement prints both."""
        return self.decimal_separator if self.mixed_decimal_separators else None


def infer_statement_conventions(
    rows: Iterable[Mapping[str, object]],
    lookup: Mapping[str, str],
    columns: CsvColumnMap = STATEMENT_COLUMNS,
) -> StatementConventions:
    """Infer one statement's date order and decimal separator from its data rows.

    Only cells holding printed text vote; a typed spreadsheet date or number
    carries no convention to infer.

    Raises:
        FinancialValidationError: The statement prints dates in both day-month
            and month-day order.
    """
    candidates = (find_column(lookup, columns.booked_date), find_column(lookup, columns.value_date))
    date_headers = tuple(header for header in candidates if header is not None)
    amount_header = find_column(lookup, columns.amount)
    printed_dates: list[str] = []
    printed_amounts: list[str] = []
    for row in rows:
        for header in date_headers:
            value = row.get(header)
            if isinstance(value, str):
                printed_dates.append(value)
        amount = row.get(amount_header) if amount_header is not None else None
        if isinstance(amount, str):
            printed_amounts.append(amount)
    day_first = infer_day_first(printed_dates)
    if day_first is None:
        raise FinancialValidationError("the statement prints dates in both day-month and month-day order")
    separator, mixed = infer_decimal_separator(printed_amounts)
    return StatementConventions(day_first=day_first, decimal_separator=separator, mixed_decimal_separators=mixed)


_AEAT_LEDGER_EXPORT_HEADERS = frozenset(
    normalize_header(header)
    for header in (
        "bucket_id",
        "transaction_id",
        "lifecycle_state",
        "booked_date",
        "effective_date",
        "amount",
        "currency",
        "direction",
        "business_classification",
    )
)
_AEAT_LEDGER_EXPORT_REFUSAL = "AEAT ledger CSV exports cannot be imported through the raw bank CSV provider"
_UNRECOGNISED_HEADERS = "CSV headers do not name a statement's date, amount and description columns"


@dataclass(frozen=True, slots=True)
class ParsedTabularTransactionRow:
    """Typed projection shared by CSV and spreadsheet statement rows."""

    provider_transaction_id: str
    booked_date: date
    value_date: date | None
    operation_date: date | None
    amount: Decimal
    direction: TransactionDirection | None
    currency: str
    description: str
    counterparty: str | None
    statement_reference: str | None
    description_from_counterparty: bool = False


class CsvProvider(FinancialProvider):
    """Ingest raw transactions from bank CSV exports.

    Finds the header row by scoring the first ten rows of the decoded text
    against :data:`STATEMENT_COLUMNS`, infers the file's date order and decimal
    separator from its data rows, then streams the rows through
    :func:`build_raw_transaction`. The
    decoder honours the ``financial_default_csv_encoding`` setting as the
    preferred encoding before falling back to a fixed
    UTF-8 / CP-1252 / ISO-8859-1 sequence.

    A CSV can provide either a source-signed amount or an explicit
    ``direction`` column. The adapter resolves that flow once at the parse
    boundary and emits magnitude-only raw transactions.
    """

    name = "CSV provider"
    source_format = SourceFormat.CSV
    # Corpus fixtures are synthetic CSVs modelled on real bank export schemas;
    # column-mapping fidelity is confirmed against published specifications.
    verification_source = "synthetic_from_bank_published_text"
    provisional_pending_specimen = False

    def __init__(self, *, protected_content: bytearray | None = None) -> None:
        """Borrow protected CSV bytes when the registered stream operation supplies them."""
        self._protected_content = protected_content

    @override
    def validate_source(self, path: Path) -> ProviderValidation:
        """Validate CSV structure, encoding, and layout support.

        Returns:
            A :class:`ProviderValidation` with the validation outcome.
        """
        try:
            rows, _, encoding, dialect = self._load_rows(path)
        except InvalidFinancialSourceError as exc:
            return ProviderValidation(
                is_valid=False,
                warnings=(str(exc),),
                statement_problem=LedgerImportStatementProblem.TABLE_UNREADABLE,
            )
        if not rows:
            return ProviderValidation(
                is_valid=False,
                warnings=("CSV file is empty",),
                statement_problem=LedgerImportStatementProblem.NO_DATA_ROWS,
                detected_encoding=encoding,
                detected_dialect=describe_dialect(dialect),
            )
        if _has_aeat_ledger_export_header(rows):
            return ProviderValidation(
                is_valid=False,
                warnings=(_AEAT_LEDGER_EXPORT_REFUSAL,),
                detected_encoding=encoding,
                detected_dialect=describe_dialect(dialect),
            )
        located = self._locate_header(rows)
        if located is None:
            return ProviderValidation(
                is_valid=False,
                warnings=(_UNRECOGNISED_HEADERS,),
                statement_problem=LedgerImportStatementProblem.COLUMNS_UNRECOGNISED,
                detected_encoding=encoding,
                detected_dialect=describe_dialect(dialect),
            )
        header_index, headers, lookup = located
        if len(rows) <= header_index + 1:
            return ProviderValidation(
                is_valid=False,
                warnings=("CSV has no data rows after the header",),
                statement_problem=LedgerImportStatementProblem.NO_DATA_ROWS,
                detected_encoding=encoding,
                detected_dialect=describe_dialect(dialect),
            )
        try:
            infer_statement_conventions((_row_to_mapping(headers, row) for row in rows[header_index + 1 :]), lookup)
        except FinancialValidationError as exc:
            return ProviderValidation(
                is_valid=False,
                warnings=(str(exc),),
                detected_encoding=encoding,
                detected_dialect=describe_dialect(dialect),
            )
        warnings = _csv_source_warnings(rows, header_index, headers, lookup)
        return ProviderValidation(
            is_valid=True,
            warnings=tuple(warnings),
            detected_encoding=encoding,
            detected_dialect=describe_dialect(dialect),
        )

    @override
    def statement_account(self, path: Path, *, source_sha256: str) -> str | None:
        """Return the one IBAN a statement prints above its header row, or ``None``.

        Banks print the account the export covers in a preamble before the
        column header. Only a cell that is a checksum-valid IBAN counts, and a
        preamble naming two different IBANs names no single account.
        """
        try:
            rows, loaded_sha256, _, _ = self._load_rows(path)
        except InvalidFinancialSourceError:
            return None
        if loaded_sha256 != source_sha256:
            return None
        located = self._locate_header(rows)
        if located is None:
            return None
        accounts = {
            iban for row in rows[: located[0]] for cell in row if (iban := canonical_valid_iban(cell)) is not None
        }
        return next(iter(accounts)) if len(accounts) == 1 else None

    @override
    def ingest(self, path: Path) -> Iterator[ParsedLedgerRow]:
        """Yield :class:`ParsedLedgerRow` records (magnitude + direction) from the CSV source."""
        _logger.debug("csv_provider ingest: loading source")
        rows, source_sha256, _, _ = self._load_rows(path)
        if _has_aeat_ledger_export_header(rows):
            raise InvalidFinancialSourceError(_AEAT_LEDGER_EXPORT_REFUSAL)
        located = self._locate_header(rows)
        if located is None:
            raise InvalidFinancialSourceError(_UNRECOGNISED_HEADERS)
        header_index, headers, lookup = located
        data_rows = rows[header_index + 1 :]
        try:
            conventions = infer_statement_conventions((_row_to_mapping(headers, row) for row in data_rows), lookup)
        except FinancialValidationError as exc:
            raise InvalidFinancialSourceError(str(exc)) from None
        mapped_rows = [_row_to_mapping(headers, row) for row in data_rows]
        summary = summary_row_positions(mapped_rows, lookup)
        movements: list[ParsedLedgerRow] = []
        findings: list[LedgerImportRowFinding] = []
        set_aside: list[LedgerImportRowFinding] = []
        self.record_set_aside_rows(())
        self.record_mixed_decimal_separator(conventions.separator_of_a_mixed_statement)
        for position, raw_fields in enumerate(mapped_rows):
            source_row_index = header_index + 2 + position
            if row_is_blank(raw_fields) or position in summary:
                continue
            outcome = read_tabular_movement(
                provider=self,
                path=path,
                conventions=conventions,
                lookup=lookup,
                raw_fields=raw_fields,
                typed_fields=raw_fields,
                synthetic_provider_name=self.name,
                source_sha256=source_sha256,
                source_row_index=source_row_index,
            )
            if isinstance(outcome, ParsedLedgerRow):
                movements.append(outcome)
            elif (zero := zero_amount_row(outcome)) is not None:
                set_aside.append(zero)
            else:
                findings.extend(outcome)
        refuse_invalid_rows(
            findings,
            valid_row_count=len(movements),
            provider_name=self.name,
            mixed_decimal_separator=conventions.separator_of_a_mixed_statement,
        )
        check_summary_totals(
            (mapped_rows[position] for position in sorted(summary)), lookup, conventions, movements, "CSV"
        )
        self.record_set_aside_rows(tuple(set_aside))
        yield from movements

    def _load_rows(
        self,
        path: Path,
    ) -> tuple[list[list[str]], str, str, type[csv.Dialect]]:
        """Decode and parse the CSV file into raw rows."""
        source_bytes = self._read_source_bytes(path) if self._protected_content is None else self._protected_content
        source_sha256 = self._compute_sha256(source_bytes)
        text, encoding = self._decode_bytes(source_bytes)
        try:
            dialect = self._sniff_dialect(text)
            rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]
        except csv.Error:
            # The reader's message can quote the offending content, so none of it is kept.
            raise InvalidFinancialSourceError(UNREADABLE_TABLE_REFUSAL) from None
        return rows, source_sha256, encoding, dialect

    def _decode_bytes(self, source_bytes: bytes | bytearray) -> tuple[str, str]:
        """Decode bytes through the shared tabular codec chain."""
        try:
            text, encoding, _ = decode_tabular_bytes(source_bytes)
        except TabularSourceError as exc:
            raise InvalidFinancialSourceError(resolve_error_message(exc)) from exc
        return text, encoding

    def _sniff_dialect(self, text: str) -> type[csv.Dialect]:
        """Choose the delimiter under which the file names a statement's columns.

        The shared whole-file rectangle score ranks the candidates. A short file
        whose descriptions print several `` | `` separators can make ``|``
        outscore ``,``: every row then splits inside its quoted description and
        no header is left. A statement names its columns in a header, so the
        best-ranked candidate under which one is found wins; with none found the
        best rectangle does, and the header refusal names the file.
        """
        ranked = _ranked_delimiters(text)
        for delimiter in ranked:
            dialect = _delimited_dialect(delimiter)
            try:
                leading = [
                    [cell.strip() for cell in row]
                    for row in islice(csv.reader(io.StringIO(text), dialect), _HEADER_SEARCH_ROWS)
                ]
            except csv.Error:
                continue
            if self._locate_header(leading) is not None:
                return dialect
        return _delimited_dialect(ranked[0]) if ranked else csv.excel

    def _locate_header(self, rows: list[list[str]]) -> tuple[int, list[str], Mapping[str, str]] | None:
        """Locate the row that best names the statement columns, or ``None`` when none does."""
        best: tuple[int, list[str], Mapping[str, str]] | None = None
        best_score = -1
        for index, row in enumerate(rows[:_HEADER_SEARCH_ROWS]):
            if not any(cell.strip() for cell in row):
                continue
            lookup = header_lookup(row)
            score = layout_score(lookup)
            if score > best_score:
                best = (index, row, lookup)
                best_score = score
        if best_score < _MINIMUM_HEADER_SCORE:
            return None
        return best


def _ranked_delimiters(text: str) -> tuple[str, ...]:
    """The candidate delimiters that split ``text`` into a rectangle, best whole-file score first.

    Equal scores keep the shared candidate order, as the shared detector does.
    """
    scored = [
        (score_delimiter(text, delimiter, '"')[0], position, delimiter)
        for position, delimiter in enumerate(CANDIDATE_DELIMITERS)
    ]
    return tuple(delimiter for score, _, delimiter in sorted(scored, key=lambda item: (-item[0], item[1])) if score > 0)


def _delimited_dialect(delimiter: str) -> type[csv.Dialect]:
    class _DetectedDialect(csv.excel):
        pass

    _DetectedDialect.delimiter = delimiter
    return _DetectedDialect


def _csv_source_warnings(
    rows: list[list[str]], header_index: int, headers: list[str], lookup: Mapping[str, str]
) -> list[str]:
    """Report currency fallback and printed summary rows after convention admission."""
    warnings: list[str] = []
    if not bool(find_column(lookup, STATEMENT_COLUMNS.currency)):
        warnings.append(f"CSV has no currency column; falling back to {default_currency()}")
    summary = summary_row_positions([_row_to_mapping(headers, row) for row in rows[header_index + 1 :]], lookup)
    if summary:
        warnings.append(
            f"CSV ends with {len(summary)} summary row(s) that are not movements; "
            "a printed total must equal the sum of the movements",
        )
    return warnings


def header_lookup(headers: list[str]) -> dict[str, str]:
    """Build normalized->original header lookup for alias resolution.

    A header closing with a currency code, bare or bracketed (``amount_eur``,
    ``Importe (EUR)``), also answers to the name before the code, unless
    another header already carries that name.
    """
    lookup = {normalize_header(header): header for header in headers if header.strip()}
    for normalized, header in tuple(lookup.items()):
        match = _CURRENCY_SUFFIX_RE.match(normalized)
        if match is not None and match.group(2).upper() in CURRENCY_CODES:
            lookup.setdefault(match.group(1), header)
    return lookup


def summary_row_positions(rows: Sequence[Mapping[str, str]], lookup: Mapping[str, str]) -> frozenset[int]:
    """Return the positions of the summary rows an export appends after its movements.

    A spreadsheet-made export may close with a ``TOTAL`` or ``Saldo final`` row,
    whose date cell names the row in words instead of printing a date. Only the
    trailing run of such rows qualifies: a row without a date between movements
    is still refused as unreadable.
    """
    date_header = find_column(lookup, STATEMENT_COLUMNS.booked_date)
    positions: set[int] = set()
    for position in range(len(rows) - 1, -1, -1):
        fields = rows[position]
        if row_is_blank(fields):
            continue
        cell = fields.get(date_header, "") if date_header is not None else ""
        if not cell.strip() or any(char.isdigit() for char in cell):
            break
        positions.add(position)
    return frozenset(positions)


def check_summary_totals(
    summary_rows: Iterable[Mapping[str, str]],
    lookup: Mapping[str, str],
    conventions: StatementConventions,
    movements: Sequence[ParsedLedgerRow],
    context: str,
) -> None:
    """Refuse a summary row whose printed amount is not the sum of the movements.

    A total the movements do not add up to means a movement was lost or
    misread, so the export is refused whole rather than imported short.

    Raises:
        InvalidFinancialSourceError: A summary amount is unreadable or does not
            equal the signed sum of the movements.
    """
    amount_header = find_column(lookup, STATEMENT_COLUMNS.amount)
    if amount_header is None:
        return
    net = sum(
        (row.raw.amount if row.direction is TransactionDirection.INCOMING else -row.raw.amount for row in movements),
        Decimal(0),
    )
    for fields in summary_rows:
        printed = fields.get(amount_header, "").strip()
        if not printed:
            continue
        try:
            total = parse_statement_amount(printed, decimal_separator=conventions.decimal_separator)
        except (ValueError, FinancialValidationError):
            raise InvalidFinancialSourceError(f"{context}: the summary row's amount is not a readable amount") from None
        if total != net:
            raise InvalidFinancialSourceError(
                f"{context}: the summary row's total does not equal the sum of the movements",
            )


def layout_score(lookup: Mapping[str, str], columns: CsvColumnMap = STATEMENT_COLUMNS) -> int:
    """Return how well one header row names the statement columns."""
    required = (
        find_column(lookup, columns.booked_date),
        find_column(lookup, columns.amount),
        find_column(lookup, columns.description),
    )
    if any(column is None for column in required):
        return 0
    score = 3
    optional_groups = (
        columns.value_date,
        columns.currency,
        columns.counterparty,
        columns.external_id,
    )
    for aliases in optional_groups:
        if aliases and bool(find_column(lookup, aliases)):
            score += 1
    return score


def _has_aeat_ledger_export_header(rows: list[list[str]]) -> bool:
    """Return whether the CSV contains the canonical ledger export header."""
    return any(set(header_lookup(row)) >= _AEAT_LEDGER_EXPORT_HEADERS for row in rows[:10] if any(row))


@lru_cache(maxsize=512)
def _normalized_aliases(aliases: tuple[str, ...]) -> tuple[str, ...]:
    # Every row of a statement resolves the same alias tuples; normalizing them
    # once rather than per row and per alias was most of a large file's read.
    return tuple(normalize_header(alias) for alias in aliases)


def find_column(lookup: Mapping[str, str], aliases: tuple[str, ...]) -> str | None:
    """Resolve the first matching original header for ``aliases``."""
    for alias in _normalized_aliases(aliases):
        header = lookup.get(alias)
        if header is not None:
            return header
    return None


def _row_to_mapping(headers: list[str], row: list[str]) -> dict[str, str]:
    """Convert one parsed CSV row into the stored raw-field mapping."""
    padded = row + [""] * max(0, len(headers) - len(row))
    return {header: padded[index] if index < len(padded) else "" for index, header in enumerate(headers)}


def row_is_blank(raw_fields: Mapping[str, str]) -> bool:
    """Return whether a parsed source row carries no usable values."""
    return not any(value.strip() for value in raw_fields.values())


def parse_tabular_transaction_row(
    *,
    conventions: StatementConventions,
    lookup: Mapping[str, str],
    raw_fields: Mapping[str, str],
    typed_fields: Mapping[str, object],
    synthetic_provider_name: str,
    source_sha256: str,
    source_row_index: int,
) -> ParsedTabularTransactionRow | tuple[LedgerImportRowFinding, ...]:
    """Project one statement row into typed transaction fields, or name every field it cannot supply.

    Every field is read even after one fails, so a row with two problems is
    reported with both. A blank value date is no problem: the row keeps none,
    and every ledger reader takes the booking date where a row has no value
    date.
    """
    columns = STATEMENT_COLUMNS
    findings: list[LedgerImportRowFinding] = []

    def finding(field: LedgerImportRowField, problem: LedgerImportRowProblem) -> None:
        findings.append(LedgerImportRowFinding(row=source_row_index, field=field, problem=problem))

    def optional_date(aliases: tuple[str, ...], field: LedgerImportRowField) -> date | None:
        resolved = _typed_value_and_header_from_aliases(typed_fields, lookup, aliases)
        if resolved is None:
            return None
        header, value = resolved
        try:
            return parse_date_value(value, day_first=conventions.day_first, label=header)
        except (ValueError, FinancialValidationError):
            finding(field, LedgerImportRowProblem.UNREADABLE)
            return None

    statement_reference = _value_from_aliases(raw_fields, lookup, columns.external_id)
    transaction_id = statement_reference
    if transaction_id is None:
        transaction_id = synthesize_transaction_id(
            provider_name=synthetic_provider_name,
            source_sha256=source_sha256,
            source_row_index=source_row_index,
        )
    booked_date: date | None = None
    if _typed_value_and_header_from_aliases(typed_fields, lookup, columns.booked_date) is None:
        finding(LedgerImportRowField.BOOKED_DATE, LedgerImportRowProblem.MISSING)
    else:
        booked_date = optional_date(columns.booked_date, LedgerImportRowField.BOOKED_DATE)
    value_date = optional_date(columns.value_date, LedgerImportRowField.VALUE_DATE)
    operation_date = optional_date(columns.operation_date, LedgerImportRowField.OPERATION_DATE)
    amount: Decimal | None = None
    amount_value = _typed_value_from_aliases(typed_fields, lookup, columns.amount)
    if amount_value is None:
        finding(LedgerImportRowField.AMOUNT, LedgerImportRowProblem.MISSING)
    else:
        try:
            amount = parse_statement_amount(amount_value, decimal_separator=conventions.decimal_separator)
        except (ValueError, ArithmeticError, FinancialValidationError):
            finding(LedgerImportRowField.AMOUNT, LedgerImportRowProblem.UNREADABLE)
        else:
            if amount == Decimal("0"):
                finding(LedgerImportRowField.AMOUNT, LedgerImportRowProblem.ZERO_AMOUNT)
    direction: TransactionDirection | None = None
    try:
        direction = _direction_from_aliases(raw_fields, lookup, columns.direction)
    except FinancialValidationError:
        blank = not archive_cell_text(raw_fields.get(find_column(lookup, columns.direction) or "", ""))
        finding(
            LedgerImportRowField.DIRECTION,
            LedgerImportRowProblem.MISSING if blank else LedgerImportRowProblem.UNREADABLE,
        )
    currency: str | None = None
    try:
        currency = currency_from_aliases(raw_fields, lookup, columns.currency, "statement row")
    except FinancialValidationError:
        finding(LedgerImportRowField.CURRENCY, LedgerImportRowProblem.UNREADABLE)
    counterparty = _value_from_aliases(raw_fields, lookup, columns.counterparty)
    description = row_description(_value_from_aliases(raw_fields, lookup, columns.description), counterparty)
    if findings or booked_date is None or amount is None or currency is None:
        return tuple(findings)
    return ParsedTabularTransactionRow(
        provider_transaction_id=transaction_id,
        booked_date=booked_date,
        value_date=value_date,
        operation_date=operation_date,
        amount=amount,
        direction=direction,
        currency=currency,
        description=description.text,
        counterparty=counterparty,
        statement_reference=statement_reference,
        description_from_counterparty=description.from_counterparty,
    )


def read_tabular_movement(
    *,
    provider: FinancialProvider,
    path: Path,
    conventions: StatementConventions,
    lookup: Mapping[str, str],
    raw_fields: Mapping[str, str],
    typed_fields: Mapping[str, object],
    synthetic_provider_name: str,
    source_sha256: str,
    source_row_index: int,
) -> ParsedLedgerRow | tuple[LedgerImportRowFinding, ...]:
    """Read one tabular statement row as a ledger movement, or name why it is not one.

    The one row step the CSV and spreadsheet providers share, so both name a
    refused row the same way.
    """
    parsed = parse_tabular_transaction_row(
        conventions=conventions,
        lookup=lookup,
        raw_fields=raw_fields,
        typed_fields=typed_fields,
        synthetic_provider_name=synthetic_provider_name,
        source_sha256=source_sha256,
        source_row_index=source_row_index,
    )
    if isinstance(parsed, tuple):
        return parsed
    try:
        return build_provider_row(
            provider=provider,
            path=path,
            source_sha256=source_sha256,
            source_row_index=source_row_index,
            parsed=parsed,
            raw_fields=raw_fields,
        )
    except (ValueError, FinancialValidationError, InvalidFinancialSourceError):
        # The fields read, but together they are not a movement the ledger holds.
        return (LedgerImportRowFinding(row=source_row_index, field=None, problem=LedgerImportRowProblem.INVALID),)


def zero_amount_row(findings: Sequence[LedgerImportRowFinding]) -> LedgerImportRowFinding | None:
    """The finding that sets a row aside because its amount is zero, or ``None`` when no finding does.

    A zero-amount row moves no money, so it is not a movement whatever else it
    leaves blank: it is set aside and named, never refused and never stored.
    """
    return next((item for item in findings if item.problem is LedgerImportRowProblem.ZERO_AMOUNT), None)


def refuse_invalid_rows(
    findings: Sequence[LedgerImportRowFinding],
    *,
    valid_row_count: int,
    provider_name: str,
    mixed_decimal_separator: DecimalSeparatorValue | None,
) -> None:
    """Refuse the statement when any row is not a valid movement, naming every such row.

    Raises:
        LedgerImportInvalidRowsError: When ``findings`` is not empty.
    """
    if not findings:
        return
    refused_rows = len({item.row for item in findings})
    _logger.warning("%s: statement refused invalid_rows=%d valid_rows=%d", provider_name, refused_rows, valid_row_count)
    raise LedgerImportInvalidRowsError(
        f"{refused_rows} statement row(s) are not valid movements",
        findings=tuple(findings),
        valid_row_count=valid_row_count,
        mixed_decimal_separator=mixed_decimal_separator,
    )


def build_provider_row(
    *,
    provider: FinancialProvider,
    path: Path,
    source_sha256: str,
    source_row_index: int,
    parsed: ParsedTabularTransactionRow,
    raw_fields: Mapping[str, str],
) -> ParsedLedgerRow:
    """Emit the ledger row for one parsed tabular statement row.

    Shared post-parse tail for the CSV and spreadsheet providers. Delegates to
    :func:`build_raw_transaction` for the magnitude/provenance
    :class:`~domain.transactions.raw_transaction.RawTransaction` and its sign-derived
    direction, then overrides the flow with ``parsed.direction`` when the
    layout carried an explicit direction column. The direction-at-parse-boundary
    contract is unchanged: the sign is consumed exactly once, at the adapter
    boundary.
    """
    built = build_raw_transaction(
        provider=provider,
        path=path,
        source_sha256=source_sha256,
        source_row_index=source_row_index,
        provider_transaction_id=parsed.provider_transaction_id,
        booked_date=parsed.booked_date,
        value_date=parsed.value_date,
        amount=parsed.amount,
        currency=parsed.currency,
        counterparty=parsed.counterparty,
        description=parsed.description,
        raw_fields=raw_fields,
        statement_reference=parsed.statement_reference,
        description_from_counterparty=parsed.description_from_counterparty,
    )
    return ParsedLedgerRow(
        raw=built.raw,
        direction=parsed.direction if parsed.direction is not None else built.direction,
        operation_date=parsed.operation_date,
    )


def _value_from_aliases(
    raw_fields: Mapping[str, str],
    lookup: Mapping[str, str],
    aliases: tuple[str, ...],
) -> str | None:
    """Resolve and read the first non-empty value for a logical column."""
    header = find_column(lookup, aliases)
    if header is None:
        return None
    value = raw_fields.get(header, "")
    normalized = archive_cell_text(value)
    return normalized or None


def currency_from_aliases(
    raw_fields: Mapping[str, str],
    lookup: Mapping[str, str],
    aliases: tuple[str, ...],
    context: str,
) -> str:
    """Resolve, default, and validate the optional currency column.

    The ISO 4217 shape policy is owned by
    :func:`~core.parsing.codes.normalise_iso_4217_currency`, shared with the OFX
    statement header and with the persisted
    :class:`~domain.transactions.raw_transaction.RawTransaction`; only the column-naming
    context of the refusal is built here.
    """
    header = find_column(lookup, aliases)
    if header is None:
        return default_currency()
    raw = archive_cell_text(raw_fields.get(header, ""))
    if not raw:
        return default_currency()
    try:
        return normalise_iso_4217_currency(raw)
    except CoreValidationError:
        raise FinancialValidationError(
            "currency field must be a three-letter ISO 4217 code",
        ) from None


def _typed_value_from_aliases(
    raw_fields: Mapping[str, object],
    lookup: Mapping[str, str],
    aliases: tuple[str, ...],
) -> object | None:
    """Resolve and read the first non-empty typed value for a logical column."""
    header = find_column(lookup, aliases)
    if header is None:
        return None
    value = raw_fields.get(header, "")
    return value if archive_cell_text(value) else None


def _typed_value_and_header_from_aliases(
    raw_fields: Mapping[str, object],
    lookup: Mapping[str, str],
    aliases: tuple[str, ...],
) -> tuple[str, object] | None:
    """Resolve and read the first non-empty typed value with its source header."""
    header = find_column(lookup, aliases)
    if header is None:
        return None
    value = raw_fields.get(header, "")
    return (header, value) if archive_cell_text(value) else None


def _direction_from_aliases(
    raw_fields: Mapping[str, str],
    lookup: Mapping[str, str],
    aliases: tuple[str, ...],
) -> TransactionDirection | None:
    """Resolve an optional explicit transaction direction column."""
    header = find_column(lookup, aliases)
    if header is None:
        return None
    raw = archive_cell_text(raw_fields.get(header, ""))
    if not raw:
        raise FinancialValidationError("missing direction value")
    normalized = "_".join(raw.replace("-", " ").replace("_", " ").upper().split())
    try:
        return TransactionDirection(normalized)
    except ValueError:
        expected = ", ".join(direction.value for direction in TransactionDirection)
        raise FinancialValidationError(f"unsupported direction value; expected one of {expected}") from None
