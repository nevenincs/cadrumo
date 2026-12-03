"""Statement ingest for tabular exports of no recognised fixed layout.

:class:`MappedTabularProvider` is the last provider detection tries. Every
exact fixed-layout parser — the CSV layouts, the spreadsheets, OFX — is offered
the file first, and this lane sees it only when none of them claimed it. That
ordering is load-bearing: a known bank export must keep taking its exact
parser, because an exact layout match is a deterministic read of a known
structure, while this lane's read depends on a column-role mapping decided per
file. Letting the fallback shadow an exact provider would silently turn the
deterministic parse into an inferred one.

The lane itself is deterministic end to end. :mod:`core.tabular` resolves
the file's shape, a mapping supplies one :class:`~core.field_role.FieldRole` per column,
and :mod:`.tabular_projection` copies each cell into its role byte-for-byte.
Only the mapping is a judgement, and it is made once per file over a closed
allow-list of roles, never over a cell value.

A file is never refused for a row or a column the product does not understand:
an unmapped column is reported, and a row that will not parse is reported and
skipped while every other row still imports.

See Also:
    :func:`default_tabular_mapping_resolver`
        The single wiring point through which detection obtains a mapping.
"""

from __future__ import annotations

import csv
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import override

from .....application.ledger.column_roles import ColumnRoleReaderUnavailable, resolve_column_roles
from .....application.reader_refusal_wording import column_reader_refusal_reason
from .....core.errors.error_codes import resolve_error_message
from .....core.errors.hierarchy import CoreValidationError
from .....core.field_role import FieldRole
from .....core.logging import get_logger
from .....core.parsing.codes import normalise_iso_4217_currency
from .....core.tabular import NormalizedTable, TabularSourceError, normalize_tabular_bytes
from .....domain.transactions.raw_transaction import SourceFormat
from .base import (
    UNREADABLE_TABLE_REFUSAL,
    FinancialProvider,
    FinancialProviderError,
    FinancialValidationError,
    InvalidFinancialSourceError,
    ParsedLedgerRow,
    ProviderValidation,
    build_raw_transaction,
    default_currency,
    parse_amount_value,
    parse_date_value,
    row_description,
    synthesize_transaction_id,
)
from .tabular_projection import ColumnRoleMapping, ProjectedRow, ProjectedTable, project_table

_logger = get_logger(__name__)

#: Extensions this lane will consider. A delimited text export can arrive under
#: any of them; content normalization decides whether it is really tabular.

#: Roles that can carry a bank movement's booked date, the statement role
#: first. The column-role mapper is shared with the invoice-book lane and may
#: label a statement's date column with either member, so both are read and the
#: statement role wins when a mapping names both.
STATEMENT_DATE_ROLES: tuple[FieldRole, ...] = (FieldRole.BOOKED_DATE, FieldRole.INVOICE_DATE)

#: Roles that can carry a bank movement's amount, the statement role first, for
#: the same reason.
STATEMENT_AMOUNT_ROLES: tuple[FieldRole, ...] = (FieldRole.MOVEMENT_AMOUNT, FieldRole.GRAND_TOTAL)


def _first_value(row: ProjectedRow, roles: tuple[FieldRole, ...]) -> str | None:
    """Return the value carried under the first of ``roles`` the row maps."""
    return next((value for role in roles if (value := row.value_for(role)) is not None), None)


TabularMappingResolver = Callable[[NormalizedTable], ColumnRoleMapping | ColumnRoleReaderUnavailable | None]
"""Supplies one role per column for a normalized table, or says why it could not.

:class:`~application.ledger.column_roles.ColumnRoleReaderUnavailable` means the
model was never asked; ``None`` means no mapping was established.
"""


@dataclass(frozen=True, slots=True)
class _MappedRowFields:
    """One projected row interpreted into the fields a raw transaction needs."""

    booked_date: date
    amount: Decimal
    currency: str
    description: str
    counterparty: str | None
    external_id: str | None
    description_from_counterparty: bool


def _resolve_roles_semantically(table: NormalizedTable) -> ColumnRoleMapping | ColumnRoleReaderUnavailable | None:
    """Establish ``table``'s column roles with the semantic column-role mapper.

    The application-owned port is bound by an outer composition root. This
    inbound adapter never reaches across to the concrete outbound LLM adapter;
    a host without a bound optional capability receives ``None`` and reports
    that no role mapping was established. A composed LLM implementation keeps
    the typed missing-extra refusal at its own boundary, and reports a reader
    it could not ask as unavailable rather than as an unmappable table.
    """
    proposal = resolve_column_roles(table)
    if proposal is None or isinstance(proposal, ColumnRoleReaderUnavailable):
        return proposal
    return ColumnRoleMapping(roles=tuple(proposal.roles))


def default_tabular_mapping_resolver() -> TabularMappingResolver | None:
    """Return the mapping resolver detection uses, or ``None`` when none is installed.

    The single wiring point between this lane and whatever establishes column
    roles. It resolves to the semantic column-role mapper, which decides one
    role per column from the file's header vocabulary alone, once per file.
    Every cell is still copied by :mod:`.tabular_projection` under that
    mapping, so nothing about how values reach a row changed when this stopped
    returning ``None``.
    """
    return _resolve_roles_semantically


class MappedTabularProvider(FinancialProvider):
    """Ingest bank movements from a tabular export under a column-role mapping.

    Attributes:
        mapping_resolver: Supplies the per-file column-role mapping. Defaults
            to :func:`default_tabular_mapping_resolver`, so production wiring
            has one home; tests and callers holding their own mapping pass it
            directly.
    """

    name = "Mapped tabular provider"
    source_format = SourceFormat.CSV
    # The bundled operator exports exercising this lane are generated documents
    # modelled on real bank, ERP and expense-tool export schemas.
    verification_source = "synthetic_from_bank_published_text"
    provisional_pending_specimen = True

    def __init__(self, mapping_resolver: TabularMappingResolver | None = None) -> None:
        """Bind the resolver supplying this lane's per-file column-role mapping."""
        self.mapping_resolver: TabularMappingResolver | None = (
            mapping_resolver if mapping_resolver is not None else default_tabular_mapping_resolver()
        )

    def _mapping_validation(
        self,
        table: NormalizedTable,
        *,
        dialect_note: str,
    ) -> ColumnRoleMapping | ProviderValidation:
        """Resolve and validate the table mapping, retaining typed failure rows."""
        resolver = self.mapping_resolver
        if resolver is None:
            return ProviderValidation(
                is_valid=False,
                warnings=("no column-role mapping resolver is installed for the tabular mapping lane",),
                detected_encoding=table.dialect.encoding,
                detected_dialect=dialect_note,
            )
        mapping = resolver(table)
        if isinstance(mapping, ColumnRoleReaderUnavailable):
            return ProviderValidation(
                is_valid=False,
                warnings=(column_reader_refusal_reason(),),
                detected_encoding=table.dialect.encoding,
                detected_dialect=dialect_note,
                reader_unavailable_verdict=mapping.precondition_verdict,
                columns_unrecognised=True,
            )
        if mapping is None:
            return ProviderValidation(
                is_valid=False,
                warnings=("column roles could not be established for this table",),
                detected_encoding=table.dialect.encoding,
                detected_dialect=dialect_note,
            )
        mapped = set(mapping.roles)
        missing = [roles[0] for roles in (STATEMENT_DATE_ROLES, STATEMENT_AMOUNT_ROLES) if mapped.isdisjoint(roles)]
        if missing:
            return ProviderValidation(
                is_valid=False,
                warnings=(
                    "mapped table carries no column for "
                    f"{', '.join(role.value for role in missing)}; a bank movement needs both",
                ),
                detected_encoding=table.dialect.encoding,
                detected_dialect=dialect_note,
            )
        return mapping

    def _projected_validation(
        self,
        projected: ProjectedTable,
        table: NormalizedTable,
    ) -> tuple[list[str], int]:
        """Collect projection and row diagnostics in their established order."""
        warnings = [
            f"column {column.column_index} {column.header!r} was not mapped to a role and is not imported"
            for column in projected.unmapped_columns
        ]
        warnings.extend(
            f"role {ambiguity.role.value!r} is claimed by columns {list(ambiguity.column_indexes)}; "
            "the first is used and the rest are reported"
            for ambiguity in projected.ambiguous_roles
        )
        warnings.extend(notice.detail for notice in table.notices)
        parsed_count = 0
        for row in projected.rows:
            try:
                self._row_fields(row, table)
            except FinancialProviderError as exc:
                warnings.append(
                    f"row at line {row.source_line_number} cannot be imported: {resolve_error_message(exc)}"
                )
                continue
            parsed_count += 1
        return warnings, parsed_count

    @override
    def validate_source(self, path: Path) -> ProviderValidation:
        """Report whether the source normalizes and maps, and what was not understood.

        Validation is a full dry projection: every column the mapping did not
        establish and every row that will not parse is reported here, so the
        operator sees the whole picture before ingest rather than one row at a
        time. The source stays valid as long as at least one row parses.
        """
        try:
            table = normalize_tabular_bytes(self._read_source_bytes(path))
        except (FinancialProviderError, TabularSourceError) as exc:
            return ProviderValidation(is_valid=False, warnings=(str(exc),))
        except csv.Error:
            return ProviderValidation(is_valid=False, warnings=(UNREADABLE_TABLE_REFUSAL,))
        dialect_note = f"delimiter={table.dialect.delimiter!r},decimal={table.dialect.decimal_separator!r}"
        mapping = self._mapping_validation(table, dialect_note=dialect_note)
        if isinstance(mapping, ProviderValidation):
            return mapping
        projected = project_table(table, mapping)
        warnings, parsed_count = self._projected_validation(projected, table)
        if parsed_count == 0:
            warnings.append("no row of the mapped table could be parsed")
        return ProviderValidation(
            is_valid=parsed_count > 0,
            warnings=tuple(warnings),
            detected_encoding=table.dialect.encoding,
            detected_dialect=dialect_note,
        )

    @override
    def ingest(self, path: Path) -> Iterator[ParsedLedgerRow]:
        """Yield one :class:`ParsedLedgerRow` per importable row of the mapped table.

        A row that will not parse is logged and skipped; the rest still import.

        Raises:
            InvalidFinancialSourceError: The source does not normalize, its
                column-naming reader could not be asked, or no column-role
                mapping could be established for it.
        """
        source_bytes = self._read_source_bytes(path)
        source_sha256 = self._compute_sha256(source_bytes)
        try:
            table = normalize_tabular_bytes(source_bytes)
        except TabularSourceError as exc:
            raise InvalidFinancialSourceError(f"{path.name} does not normalize: {exc}") from exc
        except csv.Error:
            raise InvalidFinancialSourceError(f"{path.name} does not normalize: {UNREADABLE_TABLE_REFUSAL}") from None
        if self.mapping_resolver is None:
            raise InvalidFinancialSourceError(
                "no column-role mapping resolver is installed for the tabular mapping lane",
            )
        mapping = self.mapping_resolver(table)
        if isinstance(mapping, ColumnRoleReaderUnavailable):
            raise InvalidFinancialSourceError(f"{path.name}: {column_reader_refusal_reason()}")
        if mapping is None:
            raise InvalidFinancialSourceError(
                f"column roles could not be established for {path.name}",
            )
        projected = project_table(table, mapping)
        for row in projected.rows:
            try:
                fields = self._row_fields(row, table)
            except FinancialProviderError:
                _logger.warning(
                    "mapped_tabular: row at line %d could not be parsed; skipping",
                    row.source_line_number,
                )
                continue
            yield build_raw_transaction(
                provider=self,
                path=path,
                source_sha256=source_sha256,
                source_row_index=row.source_line_number,
                provider_transaction_id=fields.external_id
                or synthesize_transaction_id(
                    provider_name=self.name,
                    source_sha256=source_sha256,
                    source_row_index=row.source_line_number,
                ),
                booked_date=fields.booked_date,
                value_date=None,
                amount=fields.amount,
                currency=fields.currency,
                counterparty=fields.counterparty,
                description=fields.description,
                raw_fields={cell.header: cell.value for cell in row.cells},
                statement_reference=fields.external_id or None,
                description_from_counterparty=fields.description_from_counterparty,
            )

    def _row_fields(self, row: ProjectedRow, table: NormalizedTable) -> _MappedRowFields:
        """Interpret one projected row's copied values into transaction fields.

        Interpretation happens here and nowhere earlier: the projection copied
        the printed forms verbatim, and the *detected* dialect decides how the
        amount reads.
        """
        raw_date = _first_value(row, STATEMENT_DATE_ROLES)
        raw_amount = _first_value(row, STATEMENT_AMOUNT_ROLES)
        if raw_date is None or raw_amount is None:
            raise InvalidFinancialSourceError(
                f"row at line {row.source_line_number} is missing a date or an amount",
            )
        counterparty = row.value_for(FieldRole.COUNTERPARTY_NAME)
        description = row_description(row.value_for(FieldRole.NOTES), counterparty)
        if description is None:
            raise InvalidFinancialSourceError(
                f"row at line {row.source_line_number} carries no description",
            )
        return _MappedRowFields(
            booked_date=parse_date_value(raw_date, day_first=True, label="date"),
            amount=parse_amount_value(raw_amount, decimal_separator=table.dialect.decimal_separator),
            currency=self._row_currency(row),
            description=description.text,
            counterparty=counterparty,
            external_id=row.value_for(FieldRole.TRANSACTION_ID),
            description_from_counterparty=description.from_counterparty,
        )

    @staticmethod
    def _row_currency(row: ProjectedRow) -> str:
        """Return the row's ISO 4217 currency, defaulting when the table carries none."""
        raw = row.value_for(FieldRole.CURRENCY)
        if raw is None or not raw.strip():
            return default_currency()
        try:
            return normalise_iso_4217_currency(raw)
        except CoreValidationError:
            raise FinancialValidationError(
                f"row at line {row.source_line_number} currency is not a three-letter ISO 4217 code",
            ) from None
