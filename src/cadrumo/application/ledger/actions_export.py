"""Application export service for bucket-scoped manual ledger snapshots.

The export action reads a loaded
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`, writes
the chosen movements as a file a person reads (see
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
from typing import TYPE_CHECKING

from ...core.atomic_write import atomic_write_bytes
from ...core.decimal.formatting import format_decimal
from ...core.hashing import content_hash_hex
from ...core.period import Period
from ...domain.buckets.event import BucketEventObjectType, BucketEventType
from ...domain.invoices.models import Invoice
from ...domain.transactions.enums import TransactionLifecycleState
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..aggregation.invoice_iva_source import partition_invoice_payments, with_movement_side_links
from ..export.tabular import ExportSerializationFormat, serialize_tabular_rows
from .actions_common import (
    build_ledger_bucket_event,
    normalise_timestamp,
    optional_decimal,
    resolve_bucket_event_repository,
    resolve_revision_guarded_transaction_repository,
    save_transaction_catalogue_and_events,
)
from .export_readable import readable_export_table, readable_sheet_title
from .models import (
    LedgerExportCommand,
    LedgerExportResult,
    LedgerExportRow,
)
from .protocols import BucketEventHistoryCoCommitWriterProtocol, TransactionCatalogueCoCommitWriterProtocol

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


def export_ledger_transactions(
    command: LedgerExportCommand,
    *,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol,
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol,
    occurred_at: datetime | None = None,
    mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    invoices: Mapping[str, Invoice] | None = None,
    operation: PinnedAuthorityOperation | None = None,
) -> LedgerExportResult:
    """Export rows for a :class:`~cadrumo.application.ledger.models.LedgerExportCommand`.

    ``invoices`` is the profile's invoice catalogue by id; the file names each
    linked invoice from it, and without it names none. A movement that pays
    invoices states their IVA, the source a 303 declares from, in its tax
    columns; ``operation`` is the authority that partition and the invoices'
    rates are read under, and is required with ``invoices``.

    Returns:
        :class:`~cadrumo.application.ledger.models.LedgerExportResult`: The export outcome.
    """
    now = normalise_timestamp(occurred_at)
    repository = resolve_revision_guarded_transaction_repository(
        bucket_id=command.bucket_id, repository=transaction_repository
    )
    event_repository = resolve_bucket_event_repository(bucket_id=command.bucket_id, repository=bucket_event_repository)
    catalogue, catalogue_revision = repository.load_revisioned()
    rows = _ledger_export_rows(
        catalogue,
        bucket_id=command.bucket_id,
        include_inactive=command.include_inactive,
        period=command.period,
    )
    fieldnames, cells = readable_export_table(
        _ledger_export_transactions(catalogue, include_inactive=command.include_inactive, period=command.period),
        invoices=invoices or {},
        paid_invoices=_paid_invoices(catalogue, bucket_id=command.bucket_id, invoices=invoices, operation=operation),
        language=command.language,
        include_inactive=command.include_inactive,
        typed=command.export_format is ExportSerializationFormat.XLSX,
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
    save_transaction_catalogue_and_events(
        transaction_repository=repository,
        event_repository=event_repository,
        catalogue=catalogue,
        events=(event,),
        expected_catalogue_revision=catalogue_revision,
    )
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


def _paid_invoices(
    catalogue: TransactionCatalogue,
    *,
    bucket_id: str,
    invoices: Mapping[str, Invoice] | None,
    operation: PinnedAuthorityOperation | None,
) -> dict[str, tuple[Invoice, ...]]:
    """Each movement that pays invoices, with the invoices it pays, as the IVA source partition reads them.

    The link is read from either record and the whole catalogue is read, so an
    invoice paid in instalments outside the exported period still names every
    movement that pays it.
    """
    if invoices is None or len(invoices) == 0:
        return {}
    if operation is None:
        raise ValueError("a ledger export that reads invoices needs the authority they are read under")
    partition = partition_invoice_payments(
        with_movement_side_links(tuple(invoices.values()), window=catalogue),
        bucket_id=bucket_id,
        linked_movements=catalogue,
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


def _ledger_export_rows(
    catalogue: TransactionCatalogue,
    *,
    bucket_id: str,
    include_inactive: bool,
    period: Period | None = None,
) -> tuple[LedgerExportRow, ...]:
    return tuple(
        ledger_export_row(bucket_id=bucket_id, transaction=transaction)
        for transaction in _ledger_export_transactions(catalogue, include_inactive=include_inactive, period=period)
    )


def optional_text(value: str | None) -> str:
    """Render an unset optional text field as an empty export cell.

    The sibling of :func:`optional_decimal` for the string columns: an export
    row carries a blank cell, never the word ``None``.
    """
    return value or ""


def ledger_export_row(*, bucket_id: str, transaction: Transaction) -> LedgerExportRow:
    """Project a transaction into a ledger export row for the bucket."""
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
    "derive_ledger_export_id",
    "export_ledger_transactions",
]
