"""Read one Ledger workspace projection from an authenticated profile's stores.

:mod:`cadrumo.application.ledger.workspace` is deliberately pure: it joins
already-loaded canonical facts. Something still has to LOAD those facts for an
installed session, and doing it inside the projector would put persistence
inside a pure join. This module is that reader, and it is the only one — the
installed workbench and any other host resolve the same door rather than each
assembling the fact set their own way.

The reader performs local reads only. It opens no network client, starts no
operation, and never widens the caller's bucket: every fact is read through
the repositories the caller already bound to one authenticated profile.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from ...core.errors.hierarchy import InternalInvariantError
from ...domain.buckets.event import BucketEventType, bucket_event_order_key
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.service import INVOICE_MATCH_TOLERANCE, invoice_settlement, invoice_settling_direction
from ...domain.transactions.amount_keys import movement_amount_keys_within
from ..aggregation.ledger_filing_snapshot import FiledInvoiceReader, FiledRegisterReader, stale_filed_revisions
from ..invoices.linked_movements import read_movements_linked_to
from .action_ports import LedgerActionPorts
from .attachment_review import list_attachment_review_queue
from .business_money import read_month_totals
from .confirmation_record_repository import confirmation_record_repository
from .manual_read import summarize_manual_transactions
from .read_ports import DatedMovementPageReader
from .state_counts import ledger_state_tally
from .workspace import LEDGER_WORKSPACE_ENTRY_LIMIT, LedgerWorkspaceProjectionV1, project_ledger_workspace

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ...domain.buckets.event import BucketEventHistoryCatalogue
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.modelos.calculation_revision import CalculationRevision
    from ...domain.modelos.ledger_filing_snapshot import LedgerFilingStalenessVerdict
    from ...domain.modelos.work_unit import WorkUnitCatalogue


def read_ledger_workspace_projection(
    *,
    bucket_id: str,
    ports: LedgerActionPorts,
    calculation_revisions: Mapping[str, CalculationRevision],
    work_units: WorkUnitCatalogue,
    register_reader: FiledRegisterReader,
    invoice_reader: FiledInvoiceReader,
    invoices: InvoiceCatalogue | None = None,
    authority: PinnedAuthorityOperation,
) -> LedgerWorkspaceProjectionV1:
    """Project one profile's Ledger workspace without reading its ledger whole.

    The counts and money come from the store's plain tally and month totals,
    the entries are one page of the newest rows, and the reconciliation facts
    read only the movements an invoice can concern: those moving the settlement
    amount of an invoice still without a movement, and those an invoice names or
    that cite one. A sealed filing is compared over the rows its snapshot names.

    ``invoices`` lets a caller that has already read this bucket's invoices
    project that same snapshot; omitted, they are read here.

    The preflight report is left to the projector's own period-free default:
    tax readiness is a period-bound question, and the landing view is not
    scoped to a period, so asserting readiness here would answer a question
    the operator has not yet asked.

    Core types:
    :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
    :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.
    """
    repository = ports.transaction_repository
    invoice_catalogue = invoices if invoices is not None else ports.invoice_repository.load(operation=authority)
    events = ports.bucket_event_repository.load()
    tally_reader = ports.state_tally_reader
    tally = None if tally_reader is None else ledger_state_tally(tally_reader, None, operation=authority)
    money = read_month_totals(ports.month_totals_reader, None, operation=authority)
    if tally is None or money is None or not isinstance(repository, DatedMovementPageReader):
        raise InternalInvariantError("the Ledger workspace needs the ledger's plain counts and its date index")
    page = repository.load_date_page(
        date.min, date.max, descending=True, after=None, limit=LEDGER_WORKSPACE_ENTRY_LIMIT, operation=authority
    )
    if page is None:
        raise InternalInvariantError("the ledger's date index names a row the store holds elsewhere")
    newest_entries, _total = page

    def read_filing_staleness(
        *, revisions: Mapping[str, CalculationRevision]
    ) -> tuple[tuple[CalculationRevision, LedgerFilingStalenessVerdict], ...]:
        named = sorted(
            {
                row.transaction_id
                for revision in revisions.values()
                if revision.ledger_filing_snapshot is not None
                for row in revision.ledger_filing_snapshot.rows
            }
        )
        return stale_filed_revisions(
            revisions=revisions,
            catalogue=repository.load_by_ids(named, operation=authority),
            register_reader=register_reader,
            invoice_reader=invoice_reader,
        )

    held_invoices = tuple(invoice_catalogue.values())
    amount_keys = {
        key
        for invoice in held_invoices
        if not invoice.linked_transaction_ids
        for key in movement_amount_keys_within(
            invoice_settling_direction(invoice.kind),
            invoice.currency,
            invoice_settlement(invoice, authority=authority),
            INVOICE_MATCH_TOLERANCE,
        )
    }
    return project_ledger_workspace(
        summary=summarize_manual_transactions(bucket_id=bucket_id, ports=ports, tally=tally, money=money),
        preflight=None,
        newest_entries=newest_entries,
        unlinked_candidates=repository.load_by_ids(
            sorted(repository.transaction_ids_moving_amounts(amount_keys, operation=authority)), operation=authority
        ),
        linked_movements=read_movements_linked_to(repository, held_invoices, operation=authority),
        invoices=invoice_catalogue,
        revisions=calculation_revisions,
        work_units=work_units,
        evidence_pending_review=ledger_evidence_pending_review(bucket_id=bucket_id, ports=ports, events=events),
        last_import_count=_last_import_count(events),
        filing_staleness_reader=read_filing_staleness,
        authority=authority,
    )


def ledger_evidence_pending_review(
    *, bucket_id: str, ports: LedgerActionPorts, events: BucketEventHistoryCatalogue
) -> int | None:
    """Count evidence the operator still has to act on.

    Two queues feed the area: attachments awaiting review in the bucket's
    attachment store, and locally added invoice evidence that has been neither
    confirmed as an invoice nor declined. The confirmation store is composed
    per invocation; where it is not, the count is unmeasured rather than
    guessed.
    """
    queued = len(list_attachment_review_queue(ports.attachment_store))
    records = tuple(ports.purchase_invoice_evidence_records)
    if not records:
        return queued
    try:
        settled = set(
            confirmation_record_repository(bucket_id, None).confirmed_references(
                tuple(record.evidence_id for record in records)
            )
        )
    except InternalInvariantError:
        return None
    settled.update(
        event.object_id
        for event in events.events.values()
        if event.event_type is BucketEventType.PURCHASE_INVOICE_EVIDENCE_DRAFT_DECLINED
    )
    return queued + sum(1 for record in records if record.evidence_id not in settled)


def _last_import_count(events: BucketEventHistoryCatalogue) -> int:
    """Return how many rows the most recent ledger import added, or zero."""
    imported = sorted(
        (event for event in events.events.values() if event.event_type is BucketEventType.LEDGER_TRANSACTION_IMPORTED),
        key=bucket_event_order_key,
    )
    if not imported:
        return 0
    last_batch = imported[-1].payload.get("import_batch_id")
    return sum(1 for event in imported if event.payload.get("import_batch_id") == last_batch)


__all__ = ["ledger_evidence_pending_review", "read_ledger_workspace_projection"]
