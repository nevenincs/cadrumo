"""Bulk CSV/XLSX transport for creating catalogue :class:`Invoice` records.

The batch case: a spreadsheet of invoice rows (counterparty
NIF, invoice number, date, taxable base, IVA rate) is turned into one
:class:`~domain.invoices.models.Invoice` per row. This module is a typed transport
over :func:`~application.invoices.catalogue_creation.create_catalogue_invoice` -- the sole
sanctioned :class:`Invoice` writer (``aeat-architecture-boundaries``);
it never persists a row itself.

Each row's identity is the same content-derived
:attr:`~domain.invoices.models.Invoice.invoice_id` hash the single-invoice
``catalogue create`` verb and the evidence-confirm slice use, so a re-import of
an unchanged file is a guarded no-op per row
(``aeat-cli-contract``): an already-catalogued
identical row is reported ``skipped_duplicate``, never re-written and never
raised as an error. A malformed row (missing required field, invalid NIF,
unsupported IVA rate) is collected as a ``refused`` row carrying its 1-based
CSV row number and the failing field, and the remaining valid rows are still
applied -- partial-success semantics matching the ledger CSV import and bulk
classify pattern (``no-silent-under-declaration``: a bad row is reported, never
silently dropped).

See Also:
    :func:`~application.invoices.bulk_import.import_invoices_from_rows`
        Public application facade for applying validated bulk rows.
    :func:`~application.invoices.catalogue_creation.create_catalogue_invoice`
        Single catalogue writer invoked for every accepted row.
    :func:`~application.invoices.creation_wizard.create_invoice_via_wizard`
        Manual single-invoice path with the same writer and idempotent identity.
    :func:`~application.ledger.invoice_confirmation.persist_prepared_invoice_confirmation`
        Evidence-confirm path that also delegates the final invoice write to
        the catalogue writer.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any
from warnings import catch_warnings, filterwarnings
from zipfile import ZipFile

from pydantic import BaseModel, Field, NonNegativeInt, ValidationError

from ...core.aggregation import IntracomOperationType
from ...core.country_code import CountryCodeAlpha2
from ...core.decimal.coercion import coerce_decimal, normalize_decimal_separators
from ...core.decimal.grammar import DecimalSeparator, DecimalSeparatorValue, try_parse_canonical_decimal
from ...core.errors.hierarchy import CadrumoError
from ...core.external_constants import DEFAULT_CURRENCY, XLS_EXTENSION
from ...core.field_role import FieldRole
from ...core.hashing import sha256_hex
from ...core.hex import Hex64Str
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.codes import IsoCurrencyCode
from ...core.parsing.dates import parse_iso8601_date
from ...core.percentage import fraction_of_percentage
from ...core.period import Period, PeriodError
from ...core.tabular import TabularSourceError, coerce_cell_text, normalize_tabular_bytes
from ...core.time.clock import now
from ...core.workbook import FORMULA_CELL_REFUSAL, WorkbookCell, first_formula_cell_column
from ...core.xls_workbook import read_xls_workbook
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.invoice_legal_classification import (
    resolve_invoice_legal_classification_catalogue,
)
from ...domain.invoices.enums import InvoiceClass, require_invoice_class
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.iva.schema import InvoiceKind, IvaCategory
from ...domain.transactions.raw_transaction import RawProvenance, SourceFormat
from ..ledger.import_ports import LedgerImportReaderUnavailableError
from ..operations.secret_submission import PROTECTED_DOCUMENT_MAX_BYTES
from ..reader_refusal_wording import column_reader_refusal_reason
from .bulk_import_columns import (
    BulkImportColumnResolution,
    ColumnRoleMapper,
    resolve_bulk_import_columns,
)
from .catalogue_add_operation import declared_invoice_category
from .catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from .catalogue_creation_ports import CatalogueCreationPorts
from .source_observations import iva_category_for_operation_type

__all__ = [
    "BULK_INVOICE_IMPORT_EXTENSIONS",
    "BULK_INVOICE_IMPORT_REQUIRED_COLUMNS",
    "BulkImportSourceRow",
    "BulkInvoiceImportResult",
    "BulkInvoiceImportRow",
    "BulkInvoiceImportRowFailure",
    "BulkInvoiceImportSource",
    "import_invoices_from_rows",
    "read_bulk_invoice_import_source",
    "read_protected_invoice_workbook",
]

#: The invoice-book file kinds the importer reads, in every frontend.
BULK_INVOICE_IMPORT_EXTENSIONS: frozenset[str] = frozenset({".csv", ".tsv", ".xlsx", ".xlsm", XLS_EXTENSION})

_PROTECTED_WORKBOOK_SOURCE = Path("invoice-import.xlsx")
_PROTECTED_WORKBOOK_EXPANDED_MAX_BYTES = 64 * 1024 * 1024
_PROTECTED_WORKBOOK_MAX_MEMBERS = 1024
_PROTECTED_WORKBOOK_MAX_ROWS = 10_001  # Header and data rows, including gaps.
_PROTECTED_WORKBOOK_MAX_COLUMNS = 512
_PROTECTED_WORKBOOK_MAX_CELLS = 500_000

BULK_INVOICE_IMPORT_REQUIRED_COLUMNS: frozenset[str] = frozenset(
    {
        "counterparty_nif",
        "counterparty_name",
        "invoice_number",
        "invoice_date",
        "taxable_base",
    },
)


class BulkImportSourceRow(BaseModel):
    """One source row, its cells already keyed by the importer field they feed.

    Attributes:
        row_number: 1-based row number in the source file, header included, so
            a refusal names the row an operator counts in a spreadsheet.
        values: One cell per importer field, in the source's own
            representation. A delimited file yields text exactly as printed; a
            workbook yields the type the workbook itself chose, so a numeric
            cell is never stringified into the operator's typed-text grammar.
        provenance: Optional source-file identity for rows read by
            :func:`read_bulk_invoice_import_source`. It carries only the
            basename, file digest, and one-based row identity; manually built
            source rows leave it unset.
    """

    model_config = STRICT_FROZEN_CONFIG

    row_number: int = Field(ge=1)
    values: dict[str, object]
    provenance: RawProvenance | None = None


class BulkInvoiceImportSource(BaseModel):
    """One bulk-import file read, resolved and ready to apply.

    Attributes:
        rows: Every non-blank data row.
        resolution: How the file's own headers resolved onto importer fields,
            carrying the columns that resolved to nothing for reporting.
        decimal_separator: The convention the file writes amounts in, detected
            once for the whole file. Amounts are converted with it at parse
            time rather than being rewritten in ``rows``.
        source_sha256: The SHA-256 of the bytes the rows were parsed from: one
            read supplies both, so the digest is of exactly what was imported.
    """

    model_config = STRICT_FROZEN_CONFIG

    rows: tuple[BulkImportSourceRow, ...]
    resolution: BulkImportColumnResolution
    decimal_separator: DecimalSeparatorValue = DecimalSeparator.PERIOD
    source_sha256: Hex64Str


class BulkInvoiceImportRow(BaseModel):
    """One parsed row from a bulk invoice import CSV/XLSX file.

    Mirrors the operator fields ``aeat app ledger invoice add``
    accepts one at a time; ``taxable_base`` and ``iva_rate`` synthesise the
    single line item exactly as :func:`build_catalogue_invoice` does for the
    single-invoice verb, so a bulk row produces an identical
    :class:`~domain.invoices.models.Invoice` shape.
    """

    model_config = STRICT_FROZEN_CONFIG

    counterparty_nif: str = Field(min_length=1)
    counterparty_name: str = Field(min_length=1)
    invoice_number: str = Field(min_length=1)
    invoice_date: date
    taxable_base: Decimal
    iva_rate: Decimal | None = None
    retencion_amount: Decimal | None = None
    retencion_rate: Decimal | None = None
    currency: IsoCurrencyCode = DEFAULT_CURRENCY
    # The exchange rate the book states for a foreign row. It wins over the
    # published rate, and a euro row stating one is refused.
    fx_rate: Decimal | None = None
    # Required, and deliberately not defaulted to Spain. The counterparty's
    # country decides whether the invoice is treated as domestic or as an
    # intra-community operation, so inferring ES for a row that never stated
    # one silently reclassifies a foreign supplier as domestic and drops the
    # treatment that classification carries. A file that cannot state a
    # country per row makes the operator declare one for the whole import
    # instead; the inference is then theirs and explicit, never ours and
    # silent.
    country_code: CountryCodeAlpha2
    notes: str = ""
    # The IVA treatment and Modelo 349 clave the book states, read as the add
    # verb reads them. Without them an intra-community supply or an export
    # falls back to the domestic treatment its rate implies.
    iva_category: IvaCategory | None = None
    operation_type: IntracomOperationType | None = None
    # The recargo de equivalencia the invoice charged (LIVA art. 161). It rides
    # inside the total, so the invoice checks it against the cuota.
    recargo_amount: Decimal | None = None
    # The RD 1619/2012 class axis and the facts a factura rectificativa states.
    # They arrive together because they are refused apart: the rectification
    # facts only apply to a rectificativa, and a rectificativa needs its own
    # series (art. 6.1.a.2.º) and the number it corrects (LIVA art. 89). A row
    # stating only some of the facts imports and is blocked where the Modelo
    # 303 would declare it, which is the point: nothing is defaulted.
    invoice_class: InvoiceClass | None = None
    series: str | None = None
    rectifies_invoice_number: str | None = None
    rectification_method: str | None = None
    rectification_cause: str | None = None
    rectification_direction: str | None = None
    document_received_on: date | None = None
    # The elections and the attestation LIVA art. 89.Cinco, art. 114.Dos and
    # art. 80.Tres leave the taxpayer. A book may state them and a book may
    # not; a rectificativa whose row states none imports and is held where the
    # Modelo 303 would place it, naming the election it still needs.
    issuer_increase_election: str | None = None
    issuer_minoracion_election: str | None = None
    issuer_minoracion_regularisation_period: Period | None = None
    recipient_increase_period: Period | None = None
    art_80_tres_obligations_attested: bool | None = None
    exercised_deduction_period: Period | None = None


class BulkInvoiceImportRowFailure(BaseModel):
    """One row that could not be parsed or persisted during a bulk import."""

    model_config = STRICT_FROZEN_CONFIG

    row_number: int = Field(ge=1)
    field: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class BulkInvoiceImportResult(BaseModel):
    """Aggregate outcome of one bulk invoice import run.

    Uses the same partial-success semantics as the ledger CSV import and bulk
    classify surfaces: every parseable, non-duplicate row is created; rows that
    fail validation are collected in ``refused``; rows whose derived
    ``invoice_id`` already exists in the catalogue are counted in
    ``skipped_duplicate`` (the idempotent-guarded re-import no-op) rather than
    raised as an error.
    """

    model_config = STRICT_FROZEN_CONFIG

    rows: NonNegativeInt
    created: NonNegativeInt
    skipped_duplicate: NonNegativeInt
    refused: tuple[BulkInvoiceImportRowFailure, ...] = ()
    created_invoice_ids: tuple[str, ...] = ()


def _parse_row_date(raw: str, *, row_number: int, field: str) -> date:
    try:
        value = parse_iso8601_date(raw)
    except ValueError as exc:
        raise RowParseError(row_number=row_number, field=field, reason=f"invalid ISO-8601 date: {raw!r}") from exc
    if value is None:
        raise RowParseError(row_number=row_number, field=field, reason=f"invalid ISO-8601 date: {raw!r}")
    return value


def _parse_row_decimal(raw: object, *, row_number: int, field: str) -> Decimal:
    """Parse one spreadsheet cell into a euro-grammar :class:`~decimal.Decimal`.

    A cell that already arrives numeric — an XLSX float, int, or Decimal — is
    coerced as-is, exactly as the bank-statement importer's
    ``_already_numeric_amount`` does. The workbook, not the operator, chose
    that representation, so its precision is not the operator's grammar to
    judge; a float is routed through :func:`coerce_decimal` so the printed
    precision survives instead of the binary expansion.

    TEXT is the operator's own writing and is held to the canonical euro
    grammar. That matters for one shape specifically. A person writing
    Spanish types ``1.234`` for one thousand two hundred and thirty-four
    euros, and a bare ``Decimal`` reads it as ``1.234`` — one euro
    twenty-three, a thousandfold under-declaration of an invoice's taxable
    base, reaching Modelo 303/390 as a wrong number rather than as any kind
    of failure. The comma spellings (``1.234,56``, ``1234,56``) were always
    refused loudly; this dot-grouped one was the only one that passed
    silently, because it happens to be legal syntax for a different number.
    The two-fractional-digit cap is what separates them: no euro amount
    carries three decimals, so the shape that means "thousands" in Spanish
    can be refused without guessing which grammar was intended.

    Refusing rather than reinterpreting is the deliberate posture — the row
    is reported with its number and field so the operator corrects the
    source, and no amount is inferred on their behalf.
    """
    if isinstance(raw, Decimal):
        numeric: Decimal | None = raw
    elif isinstance(raw, bool):
        # bool is an int subclass; a TRUE cell is not an amount.
        numeric = None
    elif isinstance(raw, int):
        numeric = Decimal(raw)
    elif isinstance(raw, float):
        numeric = coerce_decimal(raw)
    else:
        numeric = try_parse_canonical_decimal(coerce_cell_text(raw), max_fraction_digits=2)
    if numeric is None or not numeric.is_finite():
        raise RowParseError(
            row_number=row_number,
            field=field,
            reason=(
                f"invalid decimal amount: {coerce_cell_text(raw)!r} — write the amount with a dot as the "
                "decimal separator, no thousands separator, and at most two decimals, so one "
                "thousand two hundred and thirty-four euros fifty-six is '1234.56'. The Spanish "
                "forms '1.234,56' and '1.234' are refused rather than guessed at, because '1.234' "
                "is also a valid way to write one euro twenty-three."
            ),
        )
    return numeric


class RowParseError(CadrumoError):
    """Internal control-flow exception carrying one row's failure detail."""

    def __init__(self, *, row_number: int, field: str, reason: str) -> None:
        super().__init__(reason)
        self.row_number = row_number
        self.field = field
        self.reason = reason


def _canonicalise_amount_text(raw: object, *, decimal_separator: DecimalSeparatorValue) -> object:
    """Rewrite a comma-convention amount into canonical form before the grammar check.

    Only text is touched, and only when the file's own detected convention says
    the comma is its decimal mark. That detection is what makes the rewrite safe:
    the ambiguity :func:`_parse_row_decimal` refuses — a bare ``1.234`` that could
    be one thousand or one point two three four — is resolved by evidence from the
    whole file rather than guessed at per cell. A dot-convention file is passed
    through untouched, so the strict grammar still governs it.

    A trailing percent sign is dropped for the same reason: a rate column printed
    ``21%`` states a rate, not a different number.
    """
    if not isinstance(raw, str):
        return raw
    text = raw.strip().removesuffix("%").strip()
    if decimal_separator != DecimalSeparator.COMMA:
        return text
    return normalize_decimal_separators(text, strip_thousands="." in text and "," in text)


def _assert_bulk_row_fields_present(raw_row: Mapping[str, object], *, row_number: int) -> None:
    missing = [column for column in BULK_INVOICE_IMPORT_REQUIRED_COLUMNS if not coerce_cell_text(raw_row.get(column))]
    if missing:
        raise RowParseError(row_number=row_number, field=missing[0], reason="required field is missing or blank")


def _parse_optional_row_decimal(
    raw_row: Mapping[str, object],
    *,
    field: str,
    row_number: int,
    decimal_separator: DecimalSeparatorValue,
) -> Decimal | None:
    raw = raw_row.get(field)
    if not coerce_cell_text(raw):
        return None
    return _parse_row_decimal(
        _canonicalise_amount_text(raw, decimal_separator=decimal_separator),
        row_number=row_number,
        field=field,
    )


def _parse_bulk_row_amounts(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    decimal_separator: DecimalSeparatorValue,
) -> tuple[Decimal, Decimal | None, Decimal | None]:
    taxable_base = _parse_row_decimal(
        _canonicalise_amount_text(raw_row.get("taxable_base"), decimal_separator=decimal_separator),
        row_number=row_number,
        field="taxable_base",
    )
    iva_rate = _parse_optional_row_decimal(
        raw_row,
        field="iva_rate",
        row_number=row_number,
        decimal_separator=decimal_separator,
    )
    retencion_amount = _parse_optional_row_decimal(
        raw_row,
        field="retencion_amount",
        row_number=row_number,
        decimal_separator=decimal_separator,
    )
    return taxable_base, iva_rate, retencion_amount


def _parse_bulk_row_retention_rate(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    decimal_separator: DecimalSeparatorValue,
    retencion_amount: Decimal | None,
) -> Decimal | None:
    """Return the row's retención rate as a fraction, or ``None``.

    A book prints the rate either as a percentage (``15``) or as a fraction
    (``0.15``); a value above one is read as a percentage, and a ``%`` suffix
    marks points whatever the value. A bare ``1`` is one per cent or the whole,
    so it is refused rather than guessed. A rate is only
    accepted beside the amount it produced: the amount is what the document
    states, and the importer never computes it from the rate. A zero rate with
    no amount is a book saying nothing was withheld, and is read as no
    retención rather than refused.
    """
    rate = _parse_optional_row_decimal(
        raw_row,
        field="retencion_rate",
        row_number=row_number,
        decimal_separator=decimal_separator,
    )
    if rate is None or (rate == 0 and retencion_amount is None):
        return None
    if retencion_amount is None:
        raise RowParseError(
            row_number=row_number,
            field="retencion_amount",
            reason="retencion_amount is required when retencion_rate is given; the amount is never derived",
        )
    marked_as_percentage = coerce_cell_text(raw_row.get("retencion_rate")).rstrip().endswith("%")
    if rate == 1 and not marked_as_percentage:
        raise RowParseError(
            row_number=row_number,
            field="retencion_rate",
            reason="a bare retencion_rate of 1 is ambiguous between one per cent and the whole; write 1% or 0.01",
        )
    return fraction_of_percentage(rate) if rate > 1 or marked_as_percentage else rate


def _parse_bulk_row_fx_rate(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    decimal_separator: DecimalSeparatorValue,
) -> Decimal | None:
    """Return the exchange rate a row states, or ``None`` when its cell is blank.

    A rate is not a euro amount: ``0.9250`` carries four decimals, so the
    two-decimal cap that refuses the Spanish thousands shape in an amount does
    not apply. The file's detected decimal convention still converts the text,
    and the bare thousands shape ``1.234`` is still refused rather than guessed.
    Whether the rate is above zero and the row is foreign is the invoice
    builder's refusal, not the parser's.
    """
    raw = raw_row.get("fx_rate")
    if not coerce_cell_text(raw):
        return None
    canonical = _canonicalise_amount_text(raw, decimal_separator=decimal_separator)
    if not isinstance(canonical, str):
        return _parse_row_decimal(canonical, row_number=row_number, field="fx_rate")
    rate = try_parse_canonical_decimal(canonical)
    if rate is None or not rate.is_finite():
        raise RowParseError(
            row_number=row_number,
            field="fx_rate",
            reason=(
                f"invalid exchange rate: {coerce_cell_text(raw)!r} — write the euro value of one unit of the "
                "row's currency with a dot as the decimal separator, so ninety-two and a half cents is '0.9250'"
            ),
        )
    return rate


def _parse_bulk_row_operation_type(raw_row: Mapping[str, object], *, row_number: int) -> IntracomOperationType | None:
    """Return the Modelo 349 clave a row states, read as the invoice reads it, or ``None`` when blank."""
    text = coerce_cell_text(raw_row.get("operation_type")).strip()
    if not text:
        return None
    try:
        return IntracomOperationType(text.upper())
    except ValueError as exc:
        accepted = ", ".join(member.value for member in IntracomOperationType)
        raise RowParseError(
            row_number=row_number,
            field="operation_type",
            reason=f"unknown Modelo 349 operation type {text!r}; accepted: {accepted}",
        ) from exc


def _parse_bulk_row_iva_treatment(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    invoice_date: date,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaCategory | None, IntracomOperationType | None]:
    """Return the IVA category and Modelo 349 clave a row states.

    The category is admitted exactly as the add verb admits it: a token the
    registry declares for the invoice date, or the row is refused. A row that
    states only the clave takes the category that clave declares, as the add
    verb and the wizard do; a stated category always wins over that fallback.
    Whether an entrega intracomunitaria states its clave is the invoice
    builder's refusal, not the parser's.
    """
    operation_type = _parse_bulk_row_operation_type(raw_row, row_number=row_number)
    category_text = coerce_cell_text(raw_row.get("iva_category")).strip()
    with validating_governed_facts(operation):
        try:
            category = declared_invoice_category(
                category_text or None,
                effective_date=invoice_date,
                authority_operation=operation,
            )
        except InvoiceValidationError as exc:
            raise RowParseError(
                row_number=row_number,
                field="iva_category",
                reason=f"IVA category {category_text!r} is not declared by the registry for {invoice_date.isoformat()}",
            ) from exc
        if category is None and operation_type is not None:
            category = iva_category_for_operation_type(operation_type, effective_date=invoice_date)
    return category, operation_type


def _parse_bulk_row_invoice_class(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    invoice_date: date,
    operation: PinnedAuthorityOperation,
) -> InvoiceClass | None:
    """Return the RD 1619/2012 class a row states, or ``None`` when it states none.

    A blank cell leaves the class to the record's own default, exactly as an
    omitted column does. A stated class must be one fact 0141 declares for the
    invoice's date, so a book cannot import a class the registry does not carry.
    """
    text = coerce_cell_text(raw_row.get("invoice_class")).strip()
    if not text:
        return None
    with validating_governed_facts(operation):
        try:
            return require_invoice_class(text, effective_date=invoice_date)
        except (RegistryValidationError, InvoiceValidationError, ValueError) as exc:
            raise RowParseError(
                row_number=row_number,
                field="invoice_class",
                reason=f"invoice class {text!r} is not declared by the registry for {invoice_date.isoformat()}",
            ) from exc


def _parse_bulk_row_rectification_facts(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    invoice_date: date,
    operation: PinnedAuthorityOperation,
) -> tuple[str | None, str | None, str | None, date | None]:
    """Return the rectification facts a row states, each admitted by the served vocabulary.

    The three token facts are checked against fact 0141's own choices for the
    invoice's date, so the importer holds no method, cause or direction list
    and a refusal names what the registry does accept. They are returned as
    text because the record projects them again on its own ``issued_at``.
    """
    with validating_governed_facts(operation):
        catalogue = resolve_invoice_legal_classification_catalogue(effective_date=invoice_date)
        method = _bulk_row_declared_token(
            raw_row,
            field="rectification_method",
            row_number=row_number,
            choices=catalogue.rectification_method_choices,
        )
        cause = _bulk_row_declared_token(
            raw_row,
            field="rectification_cause",
            row_number=row_number,
            choices=catalogue.rectification_cause_choices,
        )
        direction = _bulk_row_declared_token(
            raw_row,
            field="rectification_direction",
            row_number=row_number,
            choices=catalogue.rectification_direction_choices,
        )
    received_raw = coerce_cell_text(raw_row.get("document_received_on")).strip()
    received_on = (
        None if not received_raw else _parse_row_date(received_raw, row_number=row_number, field="document_received_on")
    )
    return method, cause, direction, received_on


#: The cell texts a book may state an attestation with. A blank cell is neither:
#: it is the unanswered state that holds an art. 80.Tres modification, which is
#: why "false" cannot be the default for an absent column.
_ROW_ATTESTATION_TRUE: frozenset[str] = frozenset({"true", "yes", "si", "sí", "1"})
_ROW_ATTESTATION_FALSE: frozenset[str] = frozenset({"false", "no", "0"})


@dataclass(frozen=True, slots=True)
class _RowRectificationElections:
    """The elections and attestation one import row states, each as given."""

    issuer_increase_election: str | None = None
    issuer_minoracion_election: str | None = None
    issuer_minoracion_regularisation_period: Period | None = None
    recipient_increase_period: Period | None = None
    art_80_tres_obligations_attested: bool | None = None
    exercised_deduction_period: Period | None = None


def _parse_bulk_row_rectification_elections(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    invoice_date: date,
    operation: PinnedAuthorityOperation,
) -> _RowRectificationElections:
    """Return the elections a row states, each admitted by its own vocabulary or grammar.

    The two election tokens come from fact 0141's choices for the invoice's
    date, as the method, cause and direction do. Each elected
    declaración-liquidación is read from the canonical display form, a filing
    year and a bare registry period code, so a calendar cell refuses under its
    own column rather than selecting a period nobody stated. The attestation is
    the one tri-state cell: blank holds the modification, false refuses it.
    """
    with validating_governed_facts(operation):
        catalogue = resolve_invoice_legal_classification_catalogue(effective_date=invoice_date)
        increase_election = _bulk_row_declared_token(
            raw_row,
            field="issuer_increase_election",
            row_number=row_number,
            choices=catalogue.issuer_increase_election_choices,
        )
        minoracion_election = _bulk_row_declared_token(
            raw_row,
            field="issuer_minoracion_election",
            row_number=row_number,
            choices=catalogue.issuer_minoracion_election_choices,
        )
    return _RowRectificationElections(
        issuer_increase_election=increase_election,
        issuer_minoracion_election=minoracion_election,
        issuer_minoracion_regularisation_period=_parse_row_elected_period(
            raw_row, field="issuer_minoracion_regularisation_period", row_number=row_number
        ),
        recipient_increase_period=_parse_row_elected_period(
            raw_row, field="recipient_increase_period", row_number=row_number
        ),
        art_80_tres_obligations_attested=_parse_row_attestation(
            raw_row, field="art_80_tres_obligations_attested", row_number=row_number
        ),
        exercised_deduction_period=_parse_row_elected_period(
            raw_row, field="exercised_deduction_period", row_number=row_number
        ),
    )


def _parse_row_elected_period(raw_row: Mapping[str, object], *, field: str, row_number: int) -> Period | None:
    """Read one elected declaración-liquidación from its canonical display form, or ``None``."""
    text = coerce_cell_text(raw_row.get(field)).strip()
    if not text:
        return None
    try:
        return Period.from_string(text)
    except PeriodError as exc:
        raise RowParseError(
            row_number=row_number,
            field=field,
            reason="must be a filing year and a registry period code, such as a year followed by 1T",
        ) from exc


def _parse_row_attestation(raw_row: Mapping[str, object], *, field: str, row_number: int) -> bool | None:
    """Read one stated attestation, keeping a blank cell apart from a stated denial."""
    text = coerce_cell_text(raw_row.get(field)).strip().lower()
    if not text:
        return None
    if text in _ROW_ATTESTATION_TRUE:
        return True
    if text in _ROW_ATTESTATION_FALSE:
        return False
    accepted = ", ".join(sorted(_ROW_ATTESTATION_TRUE | _ROW_ATTESTATION_FALSE))
    raise RowParseError(row_number=row_number, field=field, reason=f"must be one of: {accepted}")


def _bulk_row_declared_token(
    raw_row: Mapping[str, object],
    *,
    field: str,
    row_number: int,
    choices: tuple[str, ...],
) -> str | None:
    text = coerce_cell_text(raw_row.get(field)).strip()
    if not text:
        return None
    if text not in {str(choice) for choice in choices}:
        accepted = ", ".join(str(choice) for choice in choices)
        raise RowParseError(row_number=row_number, field=field, reason=f"must be one of: {accepted}")
    return text


def _bulk_row_country_code(raw_row: Mapping[str, object], *, declared_country: str | None, row_number: int) -> str:
    country_code = coerce_cell_text(raw_row.get("country_code")) or declared_country or ""
    if not country_code:
        raise RowParseError(
            row_number=row_number,
            field="country_code",
            reason="counterparty country is missing or blank; state it in the row or declare one for the import",
        )
    return country_code


def _build_bulk_invoice_row(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    invoice_date: date,
    taxable_base: Decimal,
    iva_rate: Decimal | None,
    retencion_amount: Decimal | None,
    retencion_rate: Decimal | None,
    fx_rate: Decimal | None,
    country_code: str,
    iva_category: IvaCategory | None,
    operation_type: IntracomOperationType | None,
    recargo_amount: Decimal | None,
    invoice_class: InvoiceClass | None,
    rectification_method: str | None,
    rectification_cause: str | None,
    rectification_direction: str | None,
    document_received_on: date | None,
    elections: _RowRectificationElections,
) -> BulkInvoiceImportRow:
    try:
        return BulkInvoiceImportRow(
            counterparty_nif=coerce_cell_text(raw_row.get("counterparty_nif")),
            counterparty_name=coerce_cell_text(raw_row.get("counterparty_name")),
            invoice_number=coerce_cell_text(raw_row.get("invoice_number")),
            invoice_date=invoice_date,
            taxable_base=taxable_base,
            iva_rate=iva_rate,
            retencion_amount=retencion_amount,
            retencion_rate=retencion_rate,
            currency=coerce_cell_text(raw_row.get("currency")) or DEFAULT_CURRENCY,
            fx_rate=fx_rate,
            country_code=country_code,
            notes=coerce_cell_text(raw_row.get("notes")),
            iva_category=iva_category,
            operation_type=operation_type,
            recargo_amount=recargo_amount,
            invoice_class=invoice_class,
            series=coerce_cell_text(raw_row.get("series")).strip() or None,
            rectifies_invoice_number=coerce_cell_text(raw_row.get("rectifies_invoice_number")).strip() or None,
            rectification_method=rectification_method,
            rectification_cause=rectification_cause,
            rectification_direction=rectification_direction,
            document_received_on=document_received_on,
            issuer_increase_election=elections.issuer_increase_election,
            issuer_minoracion_election=elections.issuer_minoracion_election,
            issuer_minoracion_regularisation_period=elections.issuer_minoracion_regularisation_period,
            recipient_increase_period=elections.recipient_increase_period,
            art_80_tres_obligations_attested=elections.art_80_tres_obligations_attested,
            exercised_deduction_period=elections.exercised_deduction_period,
        )
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"loc": ("row",), "msg": "invalid row"}
        field = str(first["loc"][0]) if bool(first.get("loc")) else "row"
        raise RowParseError(row_number=row_number, field=field, reason=str(first.get("msg", "invalid row"))) from exc


def _parse_bulk_invoice_row(
    raw_row: Mapping[str, object],
    *,
    row_number: int,
    operation: PinnedAuthorityOperation,
    decimal_separator: DecimalSeparatorValue = DecimalSeparator.PERIOD,
    declared_country: str | None = None,
) -> BulkInvoiceImportRow:
    """Return a validated :class:`BulkInvoiceImportRow`, or raise :class:`RowParseError`.

    Every field failure is attributed to its originating column name so a
    refusal names both the row number and the field that failed
    (``no-silent-under-declaration``) rather than a bare "row invalid".

    ``declared_country`` is the whole-import country the caller supplies when
    the source carries no country column at all. It is a fallback for a file
    that cannot express the fact, never for a row that simply left the cell
    empty: a blank cell in a file that HAS the column is an omission specific
    to that row, and is refused as one.
    """
    _assert_bulk_row_fields_present(raw_row, row_number=row_number)

    invoice_date_raw = coerce_cell_text(raw_row.get("invoice_date"))
    invoice_date = _parse_row_date(invoice_date_raw, row_number=row_number, field="invoice_date")

    # The raw cell is handed over unstringified so an already-numeric workbook
    # value keeps its own representation; only operator-written TEXT is held to
    # the euro grammar.
    taxable_base, iva_rate, retencion_amount = _parse_bulk_row_amounts(
        raw_row,
        row_number=row_number,
        decimal_separator=decimal_separator,
    )
    retencion_rate = _parse_bulk_row_retention_rate(
        raw_row,
        row_number=row_number,
        decimal_separator=decimal_separator,
        retencion_amount=retencion_amount,
    )
    fx_rate = _parse_bulk_row_fx_rate(raw_row, row_number=row_number, decimal_separator=decimal_separator)
    recargo_amount = _parse_optional_row_decimal(
        raw_row,
        field="recargo_amount",
        row_number=row_number,
        decimal_separator=decimal_separator,
    )
    country_code = _bulk_row_country_code(raw_row, declared_country=declared_country, row_number=row_number)
    iva_category, operation_type = _parse_bulk_row_iva_treatment(
        raw_row,
        row_number=row_number,
        invoice_date=invoice_date,
        operation=operation,
    )
    invoice_class = _parse_bulk_row_invoice_class(
        raw_row,
        row_number=row_number,
        invoice_date=invoice_date,
        operation=operation,
    )
    method, cause, direction, received_on = _parse_bulk_row_rectification_facts(
        raw_row,
        row_number=row_number,
        invoice_date=invoice_date,
        operation=operation,
    )
    elections = _parse_bulk_row_rectification_elections(
        raw_row,
        row_number=row_number,
        invoice_date=invoice_date,
        operation=operation,
    )
    return _build_bulk_invoice_row(
        raw_row,
        row_number=row_number,
        invoice_date=invoice_date,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        retencion_amount=retencion_amount,
        retencion_rate=retencion_rate,
        fx_rate=fx_rate,
        country_code=country_code,
        iva_category=iva_category,
        operation_type=operation_type,
        recargo_amount=recargo_amount,
        invoice_class=invoice_class,
        rectification_method=method,
        rectification_cause=cause,
        rectification_direction=direction,
        document_received_on=received_on,
        elections=elections,
    )


def _assert_required_fields_present(resolution: BulkImportColumnResolution, *, protected: bool = False) -> None:
    """Refuse a file that cannot supply a required field under any column.

    This is the one refusal the header can still cause, and it is not the
    refuse-whole this Step removed: an unknown column is reported and the file
    still imports, but a book carrying no taxable base at all has no row to
    create. The refusal names the fields, and lists what the file did carry, so
    the operator can see whether a column was simply not recognised.

    A book whose own column names only the mapping lane could read, and whose
    mapping model could not be asked, was never read. It refuses with the
    reader's verdict rather than claiming the book lacks the columns.

    Raises:
        LedgerImportReaderUnavailableError: The mapping lane was needed and
            its reader could not be asked.
        InvoiceValidationError: No column supplies a required field.
    """
    missing = BULK_INVOICE_IMPORT_REQUIRED_COLUMNS - resolution.fields_present
    if not missing:
        return
    verdict = resolution.reader_unavailable_verdict
    if verdict is not None:
        raise LedgerImportReaderUnavailableError(
            translated_message="errors.transaction.ledger_import_failed",
            context={"reason": column_reader_refusal_reason()},
            precondition_verdict=verdict,
        )
    raise InvoiceValidationError(
        "bulk invoice import file supplies no column for required field(s): " + ", ".join(sorted(missing)),
        translated_message="application.invoices.bulk_import.errors.missing_columns",
        context={
            "missing_columns": ", ".join(sorted(missing)),
            "unmapped_columns": (
                "none" if protected else ", ".join(column.header for column in resolution.unmapped_columns) or "none"
            ),
        },
    )


def _assert_country_is_answerable(
    resolution: BulkImportColumnResolution,
    *,
    declared_country: str | None,
    protected: bool = False,
) -> None:
    """Refuse a file that can state no counterparty country, before any row is read.

    A book with no country column cannot answer the question for any row, so
    letting the import run would produce one identical refusal per row and
    bury the single fact the operator needs. This raises once, up front, and
    names the recourse: add the column, or declare one country for the whole
    import. A file that HAS the column is not refused here even when cells are
    blank -- those are per-row omissions and stay per-row refusals, so the
    rows that do state a country still import.
    """
    if (declared_country is not None and declared_country) or "country_code" in resolution.fields_present:
        return
    raise InvoiceValidationError(
        "bulk invoice import file supplies no counterparty country column and no country was declared "
        "for the import; add a country_code column or declare one country for the whole file",
        translated_message="application.invoices.bulk_import.errors.country_unanswerable",
        context={
            "unmapped_columns": (
                "none" if protected else ", ".join(column.header for column in resolution.unmapped_columns) or "none"
            ),
        },
    )


def _bulk_row_provenance(
    path: Path,
    *,
    source_sha256: str,
    source_format: SourceFormat,
    ingested_at: datetime,
    row_number: int,
) -> RawProvenance:
    """Build one canonical source identity without retaining the original path."""
    return RawProvenance(
        source_path=Path(path.name),
        source_sha256=source_sha256,
        source_row_index=row_number,
        source_format=source_format,
        ingested_at=ingested_at,
        provider_name="bulk-invoice-import",
    )


def _read_delimited_source(
    path: Path,
    *,
    mapper: ColumnRoleMapper | None,
    operator_roles: Mapping[int, FieldRole] | None,
    preview: bool,
    source_bytes: bytes,
    source_sha256: str,
    ingested_at: datetime,
) -> BulkInvoiceImportSource:
    """Read a delimited invoice book of any dialect into a resolved source."""
    try:
        table = normalize_tabular_bytes(source_bytes)
    except TabularSourceError as exc:
        raise InvoiceValidationError(
            "bulk invoice import file carries no readable table",
            translated_message="application.invoices.bulk_import.errors.unreadable_table",
            context={"path_name": path.name, "detail": str(exc)},
        ) from exc
    resolution = resolve_bulk_import_columns(
        table.headers,
        mapper=mapper,
        required_fields=BULK_INVOICE_IMPORT_REQUIRED_COLUMNS,
        operator_roles=operator_roles,
    )
    if not preview:
        _assert_required_fields_present(resolution)
    field_by_index = resolution.field_by_index
    rows = tuple(
        BulkImportSourceRow(
            row_number=row.source_line_number,
            values={field: row.cells[index] for index, field in field_by_index.items() if index < len(row.cells)},
            provenance=_bulk_row_provenance(
                path,
                source_sha256=source_sha256,
                source_format=SourceFormat.CSV,
                ingested_at=ingested_at,
                row_number=row.source_line_number,
            ),
        )
        for row in table.rows
    )
    # A file written in the product's OWN column names is the operator's
    # template, and its amounts stay under the canonical euro grammar: a bare
    # ``1.234`` there is genuinely ambiguous and must refuse rather than be
    # guessed at. Only a book the mapping lane had to interpret -- foreign
    # headers, its own conventions -- is read under its detected separator,
    # where the whole file's evidence settles what a comma means. Columns the
    # operator assigned are a book the product's own names did not read either.
    return BulkInvoiceImportSource(
        rows=rows,
        resolution=resolution,
        decimal_separator=(
            table.dialect.decimal_separator
            if resolution.consulted_mapping_lane or resolution.operator_assigned
            else DecimalSeparator.PERIOD
        ),
        source_sha256=source_sha256,
    )


def _refuse_formula_cells(cells: Iterable[WorkbookCell], *, path: Path, row_number: int) -> None:
    """Refuse the book when any cell of *cells* states a formula instead of a value."""
    column_number = first_formula_cell_column(cells)
    if column_number is None:
        return
    raise InvoiceValidationError(
        f"bulk invoice import file contains formula cell at row {row_number}, "
        f"column {column_number}; {FORMULA_CELL_REFUSAL}",
        translated_message="application.invoices.bulk_import.errors.formula_cell",
        context={"path_name": path.name, "row": str(row_number), "column": str(column_number)},
    )


def _workbook_source_rows(
    rows_iter: Iterator[tuple[Any, ...]],
    *,
    path: Path,
    field_by_index: Mapping[int, str],
    source_sha256: str,
    source_format: SourceFormat,
    ingested_at: datetime,
) -> tuple[BulkImportSourceRow, ...]:
    rows: list[BulkImportSourceRow] = []
    for row_number, row_cells in enumerate(rows_iter, start=2):  # header is row 1
        _refuse_formula_cells(row_cells, path=path, row_number=row_number)
        row = [cell.value for cell in row_cells]
        if not any(cell is not None and str(cell).strip() for cell in row):
            continue
        values = {
            field: _workbook_cell_value(row[index]) if index < len(row) else None
            for index, field in field_by_index.items()
        }
        rows.append(
            BulkImportSourceRow(
                row_number=row_number,
                values=values,
                provenance=_bulk_row_provenance(
                    path,
                    source_sha256=source_sha256,
                    source_format=source_format,
                    ingested_at=ingested_at,
                    row_number=row_number,
                ),
            ),
        )
    return tuple(rows)


def _workbook_cell_value(value: object) -> object:
    # Excel represents a date-formatted calendar date as a midnight datetime.
    # Preserve a stated time so the date validator can refuse its loss.
    if isinstance(value, datetime) and value.time() == time.min:
        value = value.date()
    return value.isoformat() if isinstance(value, date) else value


def _workbook_source_from_rows(
    rows_iter: Iterator[tuple[Any, ...]],
    *,
    path: Path,
    mapper: ColumnRoleMapper | None,
    operator_roles: Mapping[int, FieldRole] | None,
    preview: bool,
    source_sha256: str,
    source_format: SourceFormat,
    ingested_at: datetime,
) -> BulkInvoiceImportSource:
    try:
        header_cells = next(rows_iter)
    except StopIteration:
        return BulkInvoiceImportSource(
            rows=(), resolution=resolve_bulk_import_columns((), mapper=None), source_sha256=source_sha256
        )
    _refuse_formula_cells(header_cells, path=path, row_number=1)
    headers = [coerce_cell_text(cell.value) for cell in header_cells]
    resolution = resolve_bulk_import_columns(
        headers,
        mapper=mapper,
        required_fields=BULK_INVOICE_IMPORT_REQUIRED_COLUMNS,
        operator_roles=operator_roles,
    )
    if not preview:
        _assert_required_fields_present(resolution)
    return BulkInvoiceImportSource(
        rows=_workbook_source_rows(
            rows_iter,
            path=path,
            field_by_index=resolution.field_by_index,
            source_sha256=source_sha256,
            source_format=source_format,
            ingested_at=ingested_at,
        ),
        resolution=resolution,
        source_sha256=source_sha256,
    )


def _read_workbook_source(
    path: Path,
    *,
    mapper: ColumnRoleMapper | None,
    operator_roles: Mapping[int, FieldRole] | None,
    preview: bool,
    source_bytes: bytes,
    source_sha256: str,
    ingested_at: datetime,
) -> BulkInvoiceImportSource:
    """Read a workbook invoice book into a resolved source.

    A workbook states its own cell types, so there is no dialect to detect: a
    numeric cell arrives numeric and keeps the representation the workbook
    chose. Only the header resolution is shared with the delimited path.

    **A formula cell is refused rather than read.** A cached value is not the
    formula's value: a sheet saved without recalculation carries whatever number
    was last computed into it, and reading that would enter a figure nobody
    typed and the formula does not produce as an invoice's taxable base --
    reaching Modelo 303/390 as a wrong number rather than as any kind of
    failure, exactly as :func:`_parse_row_decimal` refuses rather than
    reinterprets a Spanish ``1.234``. A book whose formulas were never computed
    at all is the same defect wearing a blank: refusing on the formula names the
    real cause, where reading its empty cached value would report a missing
    amount and send the operator looking at their decimal separator.

    The casilla-value spreadsheet reader and the bank-statement workbook
    provider refuse on this ground already, in these words; this is the third
    member of that family, not a new posture.
    """
    from openpyxl import load_workbook

    workbook = load_workbook(filename=BytesIO(source_bytes), read_only=True, data_only=False)
    try:
        rows_iter = iter(workbook.worksheets[0].iter_rows())
        return _workbook_source_from_rows(
            rows_iter,
            path=path,
            mapper=mapper,
            operator_roles=operator_roles,
            preview=preview,
            source_sha256=source_sha256,
            source_format=SourceFormat.XLSX,
            ingested_at=ingested_at,
        )
    finally:
        workbook.close()


def _read_xls_workbook_source(
    path: Path,
    *,
    mapper: ColumnRoleMapper | None,
    operator_roles: Mapping[int, FieldRole] | None,
    preview: bool,
    source_bytes: bytes,
    source_sha256: str,
    ingested_at: datetime,
) -> BulkInvoiceImportSource:
    """Read a legacy Excel 97-2003 invoice book exactly as :func:`_read_workbook_source` reads ``.xlsx``.

    :func:`~core.xls_workbook.read_xls_workbook` marks each formula cell
    the way ``openpyxl`` does, so the same first worksheet is read under the
    same formula refusal, header resolution and row numbering.
    """
    try:
        worksheets = read_xls_workbook(source_bytes)
    except TabularSourceError as exc:
        raise InvoiceValidationError(
            "bulk invoice import file carries no readable table",
            translated_message="application.invoices.bulk_import.errors.unreadable_table",
            context={"path_name": path.name, "detail": str(exc)},
        ) from exc
    return _workbook_source_from_rows(
        iter(worksheets[0].rows if worksheets else ()),
        path=path,
        mapper=mapper,
        operator_roles=operator_roles,
        preview=preview,
        source_sha256=source_sha256,
        source_format=SourceFormat.XLS,
        ingested_at=ingested_at,
    )


def _bounded_protected_rows(rows: Iterable[tuple[Any, ...]]) -> Iterator[tuple[Any, ...]]:
    cells = 0
    for row_number, row in enumerate(rows, start=1):
        cells += len(row)
        if (
            row_number > _PROTECTED_WORKBOOK_MAX_ROWS
            or len(row) > _PROTECTED_WORKBOOK_MAX_COLUMNS
            or cells > _PROTECTED_WORKBOOK_MAX_CELLS
        ):
            raise _protected_workbook_refusal()
        yield row


def _protected_workbook_refusal() -> InvoiceValidationError:
    return InvoiceValidationError(
        "protected invoice workbook is unreadable or exceeds the supported bounds",
        translated_message="application.invoices.bulk_import.errors.unreadable_table",
        context={"path_name": _PROTECTED_WORKBOOK_SOURCE.name, "detail": "invalid or oversized XLSX"},
    )


def _validate_protected_workbook_archive(stream: BytesIO) -> None:
    from defusedxml.ElementTree import fromstring

    with ZipFile(stream) as archive:
        entries = archive.infolist()
        if (
            len(entries) > _PROTECTED_WORKBOOK_MAX_MEMBERS
            or sum(entry.file_size for entry in entries) > _PROTECTED_WORKBOOK_EXPANDED_MAX_BYTES
            or len({entry.filename for entry in entries}) != len(entries)
        ):
            raise _protected_workbook_refusal()
        manifest_entry = archive.getinfo("[Content_Types].xml")
        if manifest_entry.file_size > 256 * 1024:
            raise _protected_workbook_refusal()
        manifest = fromstring(archive.read(manifest_entry), forbid_dtd=True)
        workbook_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
        if not any(node.get("ContentType") == workbook_type for node in manifest):
            raise _protected_workbook_refusal()


def read_protected_invoice_workbook(
    data: bytearray,
    *,
    expected_sha256: str | None,
    operator_roles: Mapping[int, FieldRole],
    preview: bool,
) -> BulkInvoiceImportSource:
    """Resolve one bounded XLSX in memory using exact or operator-assigned roles."""
    from openpyxl import load_workbook

    if not 0 < len(data) <= PROTECTED_DOCUMENT_MAX_BYTES:
        raise _protected_workbook_refusal()
    source_sha256 = sha256_hex(data)
    if expected_sha256 is not None and source_sha256 != expected_sha256:
        raise InvoiceValidationError(
            "bulk invoice import source differs from its submitted digest",
            translated_message="application.invoices.bulk_import.errors.unreadable_table",
            context={"path_name": _PROTECTED_WORKBOOK_SOURCE.name, "detail": "submitted SHA-256 digest differs"},
        )
    with BytesIO(data) as stream:
        try:
            _validate_protected_workbook_archive(stream)
            # openpyxl warnings may interpolate malformed cell values. Their
            # validation still runs and invalid values cannot become invoices.
            with catch_warnings():
                filterwarnings("ignore", category=UserWarning, module=r"openpyxl\..*")
                workbook = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
                try:
                    sheet = workbook.worksheets[0]
                    sheet.reset_dimensions()
                    source = _workbook_source_from_rows(
                        _bounded_protected_rows(sheet.iter_rows()),
                        path=_PROTECTED_WORKBOOK_SOURCE,
                        mapper=None,
                        operator_roles=operator_roles,
                        preview=True,
                        source_sha256=source_sha256,
                        source_format=SourceFormat.XLSX,
                        ingested_at=now(),
                    )
                finally:
                    workbook.close()
        except InvoiceValidationError:
            raise
        except Exception:
            # XML/ZIP/Excel parser exceptions can contain raw workbook values.
            raise _protected_workbook_refusal() from None
        finally:
            with stream.getbuffer() as buffer:
                buffer[:] = bytes(len(buffer))
    if not preview:
        _assert_required_fields_present(source.resolution, protected=True)
    return source


def read_bulk_invoice_import_source(
    path: Path,
    *,
    mapper: ColumnRoleMapper | None = None,
    expected_sha256: str | None = None,
    operator_roles: Mapping[int, FieldRole] | None = None,
    preview: bool = False,
) -> BulkInvoiceImportSource:
    """Read a CSV, TSV, XLSX/XLSM or XLS invoice book into rows keyed by importer field.

    A column whose header already names an importer field binds to it outright.
    Anything left over is put to ``mapper`` once for the whole file, and a column
    that still resolves to nothing is carried on the returned resolution for
    reporting — **the file is never refused for carrying a column the importer
    does not know**.

    ``row_number`` is 1-based against the file's own rows, so a refusal names
    exactly the row an operator would count in a spreadsheet application.

    Args:
        path: The invoice book to read.
        mapper: Establishes roles for columns neither the operator nor exact
            matching resolved.
        expected_sha256: Optional submitted source digest, checked against the
            single read before parsing or consulting the mapping lane. Without
            one the digest of that same read is computed and returned on the
            source.
        operator_roles: The role the operator assigned to a column, by its
            zero-based index; these bind before exact names and the mapper.
        preview: Report a required field no column supplies on the returned
            resolution instead of refusing the book. The source is then for
            inspection, not for applying.

    Returns:
        The resolved source, ready to apply.

    Raises:
        InvoiceValidationError: The extension is unsupported, the file cannot be
            read, a stated role is invalid for the file, or (unless ``preview``)
            no column supplies a required field.
        LedgerImportReaderUnavailableError: Only the mapping lane could read
            the book's columns, and its model could not be asked.
    """
    suffix = path.suffix.lower()
    if suffix not in BULK_INVOICE_IMPORT_EXTENSIONS:
        raise InvoiceValidationError(
            "bulk invoice import file must be .csv, .tsv, .xlsx, .xlsm or .xls",
            translated_message="application.invoices.bulk_import.errors.unsupported_extension",
            context={"path_name": path.name, "extension": suffix},
        )
    try:
        source_bytes = path.read_bytes()
    except OSError as exc:
        raise InvoiceValidationError(
            "bulk invoice import file could not be read",
            translated_message="application.invoices.bulk_import.errors.file_read_failed",
            context={"path_name": path.name, "error_type": type(exc).__name__},
        ) from exc
    source_sha256 = sha256_hex(source_bytes)
    if expected_sha256 is not None and source_sha256 != expected_sha256:
        raise InvoiceValidationError("bulk invoice import source differs from its submitted digest")
    ingested_at = now()
    if suffix in {".csv", ".tsv"}:
        return _read_delimited_source(
            path,
            mapper=mapper,
            operator_roles=operator_roles,
            preview=preview,
            source_bytes=source_bytes,
            source_sha256=source_sha256,
            ingested_at=ingested_at,
        )
    read_workbook = _read_xls_workbook_source if suffix == XLS_EXTENSION else _read_workbook_source
    return read_workbook(
        path,
        mapper=mapper,
        operator_roles=operator_roles,
        preview=preview,
        source_bytes=source_bytes,
        source_sha256=source_sha256,
        ingested_at=ingested_at,
    )


def import_invoices_from_rows(
    source: BulkInvoiceImportSource,
    *,
    bucket_id: str,
    kind: InvoiceKind,
    declared_country: str | None = None,
    ports: CatalogueCreationPorts,
    operation: PinnedAuthorityOperation | None = None,
    protected: bool = False,
) -> BulkInvoiceImportResult:
    """Create one catalogue :class:`Invoice` per valid row in *rows*.

    Every accepted row is handed to
    :func:`~application.invoices.catalogue_creation.create_catalogue_invoice` -- this
    function never persists a row itself
    (``aeat-architecture-boundaries``). Because
    :class:`~domain.invoices.models.Invoice` identity is a content-derived hash of
    ``(kind, invoice_number, issued_at, counterparty_tax_id, currency,
    grand_total)``, re-importing the identical file a second time resolves
    every row to its already-catalogued ``invoice_id`` and reports it in
    ``skipped_duplicate`` -- no second write, no raised error
    (``aeat-cli-contract``). A row whose resolved
    fields genuinely differ (a corrected amount, a new invoice number) mints a
    distinct record rather than overwriting one filer's data with another's.

    A malformed row (missing/blank required field, invalid date, unsupported
    IVA rate percentage, invalid NIF) is collected in ``refused`` with its row
    number and the failing field name; the remaining valid rows still import
    (partial-success semantics).

    ``declared_country`` states one counterparty country for the whole import.
    It is required only when the source carries no country column at all, and
    a source that carries the column ignores it row by row: an operator whose
    book cannot express the fact declares it once and consciously, rather than
    having Spain inferred for a foreign counterparty.

    Without ``operation`` the bundled published authority is leased once for
    the whole import, so every row is read and built under one generation.
    """
    if operation is None:
        with bundled_indexed_authority().operation() as indexed_operation:
            return import_invoices_from_rows(
                source,
                bucket_id=bucket_id,
                kind=kind,
                declared_country=declared_country,
                ports=ports,
                operation=indexed_operation,
                protected=protected,
            )
    _assert_country_is_answerable(source.resolution, declared_country=declared_country, protected=protected)
    catalogue = ports.invoice_repository.load()
    existing_ids = set(catalogue.invoices)

    refused: list[BulkInvoiceImportRowFailure] = []
    created = 0
    skipped_duplicate = 0
    created_ids: list[str] = []

    for source_row in source.rows:
        row_number = source_row.row_number
        try:
            parsed = _parse_bulk_invoice_row(
                source_row.values,
                row_number=row_number,
                operation=operation,
                decimal_separator=source.decimal_separator,
                declared_country=declared_country,
            )
        except RowParseError as exc:
            reason = "invalid value in this field" if protected else exc.reason
            refused.append(BulkInvoiceImportRowFailure(row_number=exc.row_number, field=exc.field, reason=reason))
            continue

        try:
            candidate = build_catalogue_invoice(
                bucket_id=bucket_id,
                kind=kind,
                counterparty_name=parsed.counterparty_name,
                counterparty_tax_id=parsed.counterparty_nif,
                counterparty_country=parsed.country_code,
                invoice_number=parsed.invoice_number,
                issued_at=parsed.invoice_date,
                taxable_base=parsed.taxable_base,
                iva_rate=parsed.iva_rate,
                retention_rate=parsed.retencion_rate,
                retention_amount=parsed.retencion_amount,
                currency=parsed.currency,
                notes=parsed.notes,
                iva_category=parsed.iva_category,
                operation_type=parsed.operation_type,
                recargo_amount=parsed.recargo_amount,
                invoice_class=parsed.invoice_class,
                series=parsed.series,
                rectifies_invoice_number=parsed.rectifies_invoice_number,
                rectification_method=parsed.rectification_method,
                rectification_cause=parsed.rectification_cause,
                rectification_direction=parsed.rectification_direction,
                document_received_on=parsed.document_received_on,
                issuer_increase_election=parsed.issuer_increase_election,
                issuer_minoracion_election=parsed.issuer_minoracion_election,
                issuer_minoracion_regularisation_period=parsed.issuer_minoracion_regularisation_period,
                recipient_increase_period=parsed.recipient_increase_period,
                art_80_tres_obligations_attested=parsed.art_80_tres_obligations_attested,
                exercised_deduction_period=parsed.exercised_deduction_period,
                declared_fx_rate=parsed.fx_rate,
                rate_provider=ports.rate_provider,
                operation=operation,
            )
        except (InvoiceValidationError, ValidationError) as exc:
            reason = "invoice failed validation"
            if not protected:
                reason = exc.errors()[0].get("msg", str(exc)) if isinstance(exc, ValidationError) else str(exc)
            refused.append(BulkInvoiceImportRowFailure(row_number=row_number, field="invoice", reason=reason))
            continue

        if candidate.invoice_id in existing_ids:
            # Guarded idempotent retry (aeat-cli-contract):
            # a re-import of the same file resolves every row to an
            # already-catalogued identity -- report it, do not re-write or raise.
            skipped_duplicate += 1
            continue

        if source_row.provenance is not None:
            candidate = candidate.model_copy(update={"provenance": source_row.provenance})

        try:
            result = create_catalogue_invoice(invoice=candidate, ports=ports)
        except InvoiceValidationError as exc:
            # A competing writer can commit this identity after our snapshot.
            # The guarded mutation sees the winner before preparing another write.
            if (
                exc.translated_message != "application.invoices.creation.errors.duplicate_invoice"
                or (exc.context or {}).get("invoice_id") != candidate.invoice_id
            ):
                raise
            skipped_duplicate += 1
        else:
            created_ids.append(result.invoice.invoice_id)
            created += 1
        existing_ids.add(candidate.invoice_id)

    return BulkInvoiceImportResult(
        rows=len(source.rows),
        created=created,
        skipped_duplicate=skipped_duplicate,
        refused=tuple(refused),
        created_invoice_ids=tuple(created_ids),
    )
