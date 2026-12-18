"""Application export service for bucket-scoped manual ledger snapshots.

The export action reads the rows of the period it is asked for, or of every
filing year one year at a time when every period is asked for, writes the
chosen movements as a file a person reads (see
:mod:`~cadrumo.application.ledger.export_readable`) through
:func:`~cadrumo.application.export.tabular.serialize_tabular_rows`, emits a
``LEDGER_TRANSACTION_EXPORTED`` bucket event, and returns
:class:`~cadrumo.application.ledger.models.LedgerExportResult`, whose
:class:`~cadrumo.application.ledger.models.LedgerExportRow` report of the same
movements stays on the machine. No importer reads the file back.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ...core.atomic_write import atomic_write_bytes
from ...core.decimal.formatting import format_decimal
from ...core.errors.hierarchy import InternalInvariantError
from ...core.hashing import content_hash_hex
from ...core.period import Period
from ...domain.buckets.event import BucketEventObjectType, BucketEventType
from ...domain.invoices.models import Invoice
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..aggregation.invoice_iva_source import partition_invoice_payments, with_movement_side_links
from ..export.tabular import ExportSerializationFormat, serialize_tabular_rows
from ..invoices.linked_movements import read_movements_linked_to
from .actions_common import (
    build_ledger_bucket_event,
    commit_with_guarded_events,
    normalise_timestamp,
    optional_decimal,
    resolve_bucket_event_repository,
    resolve_transaction_repository,
)
from .export_readable import readable_export_table, readable_sheet_title
from .manual_read import LedgerSelectionNeedsPeriodError
from .models import (
    LedgerExportCommand,
    LedgerExportResult,
    LedgerExportRow,
)
from .persistence_ports import LedgerPersistenceConflictError
from .protocols import (
    BucketEventHistoryCoCommitWriterProtocol,
    TransactionCatalogueCoCommitWriterProtocol,
    TransactionRowWriterProtocol,
)

if TYPE_CHECKING:
    from ...core.secure_object_write import SecureObjectWrite
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

#: The AEAT period code covering a whole filing year, the unit an export of every period reads.
_ANNUAL_PERIOD_CODE = "0A"


@runtime_checkable
class LedgerExportStateReader(Protocol):
    """The plain ledger reads an export brackets its rows with; neither decrypts a row."""

    def load_revision(self) -> str:
        """Return a revision that changes whenever any transaction row changes."""
        ...

    def tallied_filing_years(
        self, lifecycle_state: TransactionLifecycleState, *, operation: PinnedAuthorityOperation
    ) -> tuple[int, ...] | None:
        """Return the filing years of the rows in ``lifecycle_state``, ascending; ``None`` when untallied."""
        ...


def export_ledger_transactions(
    command: LedgerExportCommand,
    *,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol,
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol,
    occurred_at: datetime | None = None,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    invoices: Mapping[str, Invoice] | None = None,
    own_account_labels: Mapping[str, str] | None = None,
    ledger_state: LedgerExportStateReader,
    operation: PinnedAuthorityOperation,
) -> LedgerExportResult:
    """Export rows for a :class:`~cadrumo.application.ledger.models.LedgerExportCommand`.

    The rows read are the command's period's, or, when it asks for every
    period, each filing year's in turn; a command asking for neither is
    refused. ``ledger_state`` states the ledger's revision, read before the
    rows and checked again after them and when the event is recorded, so the
    file is one unchanged ledger state, and the filing years every period
    covers.

    The event is committed as a unit that opens and writes no row, because
    holding the whole catalogue to assert its revision inside the batch would
    read the whole ledger. A write that lands between the last revision check
    and that commit is therefore not seen: the event can then describe a file
    of the state just before it. The file itself is still one unchanged state.

    ``invoices`` is the profile's invoice catalogue by id; the file names each
    linked invoice from it, and without it names none. A movement that pays
    invoices states their IVA, the source a 303 declares from, in its tax
    columns; ``operation`` is the authority that partition and the invoices'
    rates are read under.

    ``own_account_labels`` maps each registered own account's identity to its
    label; the file and the report name a movement's account by that label,
    never by its identity, and leave it blank for a movement bound to none.

    Returns:
        :class:`~cadrumo.application.ledger.models.LedgerExportResult`: The export outcome.

    Raises:
        LedgerSelectionNeedsPeriodError: The command names no period and does not ask for every period.
        LedgerPersistenceConflictError: A transaction row changed while the export read or recorded it.
    """
    if command.period is None and not command.every_period:
        raise LedgerSelectionNeedsPeriodError
    now = normalise_timestamp(occurred_at)
    repository = resolve_transaction_repository(bucket_id=command.bucket_id, repository=transaction_repository)
    if not isinstance(repository, TransactionRowWriterProtocol):
        raise InternalInvariantError("a ledger export records its event through the keyed row writer")
    event_repository = resolve_bucket_event_repository(bucket_id=command.bucket_id, repository=bucket_event_repository)
    revision = ledger_state.load_revision()
    transactions = tuple(
        transaction
        for period in _export_periods(command, ledger_state=ledger_state, operation=operation)
        for transaction in _ledger_export_transactions(
            _period_rows(repository, period, operation=operation),
            include_inactive=command.include_inactive,
            period=period,
        )
    )
    if ledger_state.load_revision() != revision:
        raise LedgerPersistenceConflictError("transaction catalogue changed while the export read it")
    labels = own_account_labels or {}
    rows = tuple(
        ledger_export_row(
            bucket_id=command.bucket_id,
            transaction=transaction,
            own_account_label=_own_account_label(transaction, labels),
        )
        for transaction in transactions
    )
    fieldnames, cells = readable_export_table(
        transactions,
        invoices=invoices or {},
        paid_invoices=_paid_invoices(repository, bucket_id=command.bucket_id, invoices=invoices, operation=operation),
        own_account_labels=labels,
        language=command.language,
        include_inactive=command.include_inactive,
        typed=command.export_format is ExportSerializationFormat.XLSX,
        authority=operation,
    )
    serialized = serialize_tabular_rows(
        cells,
        fieldnames=fieldnames,
        export_format=command.export_format,
        sheet_title=readable_sheet_title(command.language),
        language=command.language,
    )
    if command.output_path is not None:
        output_path = command.output_path

        def write() -> None:
            atomic_write_bytes(output_path, serialized.payload)

        if mutation_writer is None:
            write()
        else:
            mutation_writer(write)
    export_id = derive_ledger_export_id(
        bucket_id=command.bucket_id,
        export_format=command.export_format.value,
        sha256=serialized.sha256,
        transaction_ids=tuple(row.transaction_id for row in rows),
    )
    event = build_ledger_bucket_event(
        bucket_id=command.bucket_id,
        event_type=BucketEventType.LEDGER_TRANSACTION_EXPORTED,
        occurred_at=now,
        actor=command.actor,
        object_type=BucketEventObjectType.LEDGER_EXPORT,
        object_id=export_id,
        payload={
            "source_command": command.source_command,
            "export_format": command.export_format.value,
            "include_inactive": str(command.include_inactive).lower(),
            "row_count": str(serialized.row_count),
            "byte_size": str(serialized.byte_size),
            "sha256": serialized.sha256,
            "output_path": str(command.output_path) if command.output_path is not None else "",
            "transaction_ids_sha256": content_hash_hex(tuple(row.transaction_id for row in rows)),
            "first_transaction_id": rows[0].transaction_id if rows else "",
            "last_transaction_id": rows[-1].transaction_id if rows else "",
        },
    )

    def record(event_write: SecureObjectWrite) -> None:
        # The event says what the file holds, so it is recorded only while the ledger is the state read.
        if ledger_state.load_revision() != revision:
            raise LedgerPersistenceConflictError("transaction catalogue changed since the export read it")
        repository.replace_rows_if_current_with_secure_object_writes((), (), (event_write,), operation=operation)

    commit_with_guarded_events(event_repository=event_repository, events=(event,), commit=record)
    return LedgerExportResult(
        bucket_id=command.bucket_id,
        export_id=export_id,
        export_format=serialized.format,
        media_type=serialized.media_type,
        filename_extension=serialized.filename_extension,
        row_count=serialized.row_count,
        byte_size=serialized.byte_size,
        sha256=serialized.sha256,
        fieldnames=serialized.fieldnames,
        rows=rows,
        payload=serialized.payload,
        bucket_event_ids=(event.event_id,),
    )


def _export_periods(
    command: LedgerExportCommand, *, ledger_state: LedgerExportStateReader, operation: PinnedAuthorityOperation
) -> tuple[Period, ...]:
    """The period asked for, or each filing year holding an exported row, ascending."""
    if command.period is not None:
        return (command.period,)
    states = tuple(TransactionLifecycleState) if command.include_inactive else (TransactionLifecycleState.ACTIVE,)
    years: set[int] = set()
    for state in states:
        tallied = ledger_state.tallied_filing_years(state, operation=operation)
        if tallied is None:
            raise InternalInvariantError("an export of every period needs the ledger's plain tally")
        years.update(tallied)
    return tuple(Period.from_year_and_code(year, _ANNUAL_PERIOD_CODE) for year in sorted(years))


def _period_rows(
    repository: TransactionCatalogueCoCommitWriterProtocol, period: Period, *, operation: PinnedAuthorityOperation
) -> TransactionCatalogue:
    """The rows filed in ``period``; a period without a date span files none."""
    if not period.has_date_span():
        return TransactionCatalogue()
    return repository.load_for_date_range(period.start_date, period.end_date, operation=operation)


def _paid_invoices(
    repository: TransactionCatalogueCoCommitWriterProtocol,
    *,
    bucket_id: str,
    invoices: Mapping[str, Invoice] | None,
    operation: PinnedAuthorityOperation,
) -> dict[str, tuple[Invoice, ...]]:
    """Each movement that pays invoices, with the invoices it pays, as the IVA source partition reads them.

    The link is read from either record: the movements read are those each
    invoice names and those citing one, whatever their period, so an invoice
    paid in instalments outside the exported period still names every
    movement that pays it.
    """
    if invoices is None or len(invoices) == 0:
        return {}
    held = tuple(invoices.values())
    linked = read_movements_linked_to(repository, held, operation=operation)
    partition = partition_invoice_payments(
        with_movement_side_links(held, window=linked),
        bucket_id=bucket_id,
        linked_movements=linked,
        operation=operation,
    )
    paid: dict[str, list[Invoice]] = {}
    for invoice in partition.source_invoices:
        for transaction_id in invoice.linked_transaction_ids:
            paid.setdefault(transaction_id, []).append(invoice)
    return {
        transaction_id: tuple(sorted(paying, key=lambda invoice: invoice.invoice_id))
        for transaction_id, paying in paid.items()
    }


def _ledger_export_transactions(
    catalogue: TransactionCatalogue,
    *,
    include_inactive: bool,
    period: Period | None,
) -> tuple[Transaction, ...]:
    """The movements an export takes, in date order: the one selection the file and the report share."""
    transactions = (
        transaction
        for transaction in catalogue.values()
        if (include_inactive or transaction.lifecycle_state is TransactionLifecycleState.ACTIVE)
        and (period is None or period.contains(transaction.raw.value_date or transaction.raw.booked_date))
    )
    return tuple(
        sorted(
            transactions,
            key=lambda item: (
                item.raw.value_date or item.raw.booked_date,
                item.transaction_id,
            ),
        )
    )


def optional_text(value: str | None) -> str:
    """Render an unset optional text field as an empty export cell.

    The sibling of :func:`optional_decimal` for the string columns: an export
    row carries a blank cell, never the word ``None``.
    """
    return value or ""


def _own_account_label(transaction: Transaction, labels: Mapping[str, str]) -> str:
    """The label of the own account a movement is bound to; blank when it names none or the register lost it."""
    return "" if transaction.own_account_id is None else labels.get(transaction.own_account_id, "")


def ledger_export_row(*, bucket_id: str, transaction: Transaction, own_account_label: str = "") -> LedgerExportRow:
    """Project a transaction into a ledger export row naming its own account by ``own_account_label``."""
    raw = transaction.raw
    effective_date = raw.value_date or raw.booked_date
    return LedgerExportRow(
        bucket_id=bucket_id,
        transaction_id=transaction.transaction_id,
        lifecycle_state=transaction.lifecycle_state.value,
        invoice_id=optional_text(transaction.invoice_id),
        booked_date=raw.booked_date.isoformat(),
        value_date="" if raw.value_date is None else raw.value_date.isoformat(),
        operation_date="" if transaction.operation_date is None else transaction.operation_date.isoformat(),
        accrual_date="" if transaction.accrual_date is None else transaction.accrual_date.isoformat(),
        effective_date=effective_date.isoformat(),
        amount=format_decimal(raw.amount),
        currency=raw.currency,
        direction=transaction.direction.value,
        counterparty=raw.display_counterparty,
        description=raw.description,
        source_jurisdiction=optional_text(transaction.source_jurisdiction),
        own_account_label=own_account_label,
        business_classification=transaction.business_classification.value,
        business_pct=optional_decimal(transaction.business_pct),
        category_id=optional_text(transaction.category_id),
        taxable_base=optional_decimal(transaction.taxable_base),
        iva_rate=optional_decimal(transaction.iva_rate),
        iva_amount=optional_decimal(transaction.iva_amount),
        iva_category=transaction.iva_category.value if transaction.iva_category is not None else "",
        counterparty_country=optional_text(transaction.counterparty_country),
        counterparty_identification_state=(
            transaction.counterparty_identification_state.value
            if transaction.counterparty_identification_state is not None
            else ""
        ),
        irpf_category=optional_text(transaction.irpf_category),
        usage_ratio_id=optional_text(transaction.usage_ratio_id),
        prorrata_reference=optional_text(transaction.prorrata_reference),
        purchase_invoice_evidence_id=optional_text(transaction.purchase_invoice_evidence_id),
        attachment_ids=",".join(transaction.attachment_ids),
        notes=transaction.notes,
        created_by=optional_text(transaction.created_by),
        created_source_command=optional_text(transaction.source_command),
        value_in_eur=optional_decimal(transaction.value_in_eur),
        fx_rate=optional_decimal(transaction.fx_rate),
    )


def derive_ledger_export_id(
    *,
    bucket_id: str,
    export_format: str,
    sha256: str,
    transaction_ids: tuple[str, ...],
) -> str:
    """Bind export identity to its profile, format, bytes and ordered row identities."""
    return content_hash_hex(
        {
            "bucket_id": bucket_id,
            "export_format": export_format,
            "sha256": sha256,
            "transaction_ids": transaction_ids,
        }
    )


__all__ = [
    "LedgerExportStateReader",
    "derive_ledger_export_id",
    "export_ledger_transactions",
]
