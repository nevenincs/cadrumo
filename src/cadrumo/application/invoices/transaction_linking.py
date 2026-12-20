"""Application service for explicit invoice-to-transaction linking.

:func:`link_invoice_transaction_repositories` reads the invoice and the one
movement it links by id, applies the bidirectional link, and commits both
rows in one unit of work through
:meth:`TransactionCatalogueRepository.replace_link_if_current_with_secure_object_writes`.
"""

from __future__ import annotations

from pydantic import BaseModel

from ...core.errors.hierarchy import InternalInvariantError
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.secure_object_write import SecureObjectWrite
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.enums import advance_payment_received_role
from ...domain.invoices.errors import InvoiceLinkError
from ...domain.invoices.linked_payment import linked_payment
from ...domain.invoices.models import Invoice
from ...domain.invoices.service import link_transaction, unlink_transaction
from ...domain.transactions.models import TransactionCatalogue
from ...domain.transactions.service import link_invoice, unlink_invoice
from ..ledger.actions_common import resolve_transaction_repository
from ..ledger.protocols import (
    InvoiceCatalogueCoCommitWriterProtocol,
    InvoiceCitingMovementsReaderProtocol,
    TransactionCatalogueCoCommitWriterProtocol,
    TransactionRowWriterProtocol,
)
from .linked_movements import read_movements_linked_to


class InvoiceTransactionLinkResult(BaseModel):
    """Result of a persisted bidirectional invoice link command."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: InvoiceId
    transaction_id: TransactionId
    invoice: Invoice
    invoices: InvoiceCatalogue
    transactions: TransactionCatalogue
    bucket_event_ids: tuple[str, ...] = ()


def link_invoice_transaction_catalogues(
    invoices: InvoiceCatalogue,
    transactions: TransactionCatalogue,
    *,
    invoice_id: str,
    transaction_id: str,
) -> InvoiceTransactionLinkResult:
    """Link one invoice to one transaction, returning the updated catalogues.

    Returns an :class:`InvoiceTransactionLinkResult` where the invoice and
    transaction cite each other.

    Args:
        invoices: The :class:`InvoiceCatalogue` to update with the new link.
        transactions: The :class:`TransactionCatalogue` to update with the new link.
        invoice_id: Identifier of the invoice to link.
        transaction_id: Identifier of the transaction to link; resolved to its
            canonical form against ``transactions`` before linking.
    """
    canonical_transaction_id = _canonical_transaction_id(transactions, transaction_id)
    updated_invoices = link_transaction(invoices, invoice_id, canonical_transaction_id)
    invoice = invoices.get(invoice_id)
    updated_transactions = link_invoice(
        transactions,
        canonical_transaction_id,
        invoice_id,
        invoice_counterparty=None if invoice is None else invoice.counterparty_name,
    )
    linked_invoice = updated_invoices.get(invoice_id)
    if linked_invoice is None:
        raise InvoiceLinkError(
            "invoice not found after link update",
            translated_message="application.invoices.linking.errors.linked_invoice_not_found",
            context={"invoice_id": invoice_id},
        )
    return InvoiceTransactionLinkResult(
        invoice_id=invoice_id,
        transaction_id=canonical_transaction_id,
        invoice=linked_invoice,
        invoices=updated_invoices,
        transactions=updated_transactions,
    )


def unlink_invoice_transaction_catalogues(
    invoices: InvoiceCatalogue,
    transactions: TransactionCatalogue,
    *,
    invoice_id: str,
    transaction_id: str,
    other_citing_invoice_ids: tuple[str, ...] = (),
) -> tuple[InvoiceCatalogue, TransactionCatalogue]:
    """Remove the link between one invoice and one transaction on both sides.

    The invoice drops the transaction from its ``linked_transaction_ids``. When
    the transaction's ``invoice_id`` names this invoice it passes to the first of
    ``other_citing_invoice_ids``, the other invoices the movement still pays, or
    is cleared when there is none; a side
    that does not cite the other is left as it is, so a one-sided link is
    removed too. The caller persists both catalogues in one unit of work.

    Args:
        invoices: The :class:`InvoiceCatalogue` holding the invoice side of the link.
        transactions: The :class:`TransactionCatalogue` holding the movement side.
        invoice_id: The invoice to unlink.
        transaction_id: The movement to unlink.
        other_citing_invoice_ids: The other stored invoices citing the movement, in id order.

    Returns the updated ``(invoices, transactions)`` catalogues.
    """
    canonical_transaction_id = _canonical_transaction_id(transactions, transaction_id)
    updated_invoices = unlink_transaction(invoices, invoice_id, canonical_transaction_id)
    transaction = transactions.get(canonical_transaction_id)
    updated_transactions = (
        unlink_invoice(
            transactions,
            canonical_transaction_id,
            successor_invoice_id=next(
                (other for other in other_citing_invoice_ids if other != invoice_id),
                None,
            ),
        )
        if transaction is not None and transaction.invoice_id == invoice_id
        else transactions
    )
    return updated_invoices, updated_transactions


def link_invoice_transaction_repositories(
    *,
    bucket_id: str,
    invoice_id: str,
    transaction_id: str,
    # rationale: both repositories are concrete because this writer calls the
    # adapter-only co-commit escape hatches (to_secure_object_write /
    # save_with_secure_object_writes), absent from the domain protocols.
    invoice_repository: InvoiceCatalogueCoCommitWriterProtocol | None = None,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol | None = None,
    extra_writes: tuple[SecureObjectWrite, ...] = (),
    operation: PinnedAuthorityOperation,
) -> InvoiceTransactionLinkResult:
    """Persist a bidirectional invoice link as one all-or-nothing write.

    Both sides of the link commit together: the updated invoice catalogue is
    serialised into a
    :class:`~cadrumo.core.secure_object_write.SecureObjectWrite`
    and handed to
    :meth:`~cadrumo.adapters.persistence.profile.transactions.TransactionCatalogueRepository.save_with_secure_object_writes`
    alongside the transaction-catalogue diff, so both land in the single
    :meth:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository.apply_batch`
    transaction. A crash or error mid-write rolls both back, so the catalogues
    cannot come to rest in the one-sided state
    :func:`~cadrumo.domain.invoices.service.verify_link_consistency` reports.

    Args:
        bucket_id: Profile bucket owning both catalogues.
        invoice_id: Identifier of the invoice to link.
        transaction_id: Identifier of the transaction to link, resolved to its
            canonical catalogue form before linking.
        invoice_repository: The invoice-catalogue co-commit port supplied by
            the composition root. The application layer does not construct a
            persistence adapter when it is omitted.
        transaction_repository: The transaction-catalogue co-commit port
            supplied by the composition root. The application layer does not
            construct a persistence adapter when it is omitted.
        extra_writes: Further secure-object upserts to commit in the same
            unit of work as the link, such as the caller's bucket-event
            history. Treated as opaque: this service commits them atomically
            with the two catalogues but never inspects or constructs them, so
            the invoice layer stays free of event-history concerns.
        operation: The pinned authority operation the caller holds.

    Both repositories are application-owned co-commit ports. Their concrete
    secure-object implementations are supplied by an outer composition root;
    this module owns only the atomic linkage orchestration.

    Returns an :class:`InvoiceTransactionLinkResult` with the updated
    invoice and transaction catalogues after the link is written.
    """
    if invoice_repository is None or transaction_repository is None:
        raise InvoiceLinkError(
            "invoice and transaction repository ports are required for atomic linkage",
            context={"bucket_id": bucket_id},
        )
    invoices_repo = invoice_repository
    transactions_repo = resolve_transaction_repository(bucket_id=bucket_id, repository=transaction_repository)
    if not isinstance(transactions_repo, TransactionRowWriterProtocol):
        raise InternalInvariantError("an invoice link needs the ledger's guarded row writes")
    # The link changes one invoice: it is read and written by its key, guarded
    # on that row, so a concurrent change to it refuses before either side is
    # replaced and no other invoice is read or contended with.
    invoice_catalogue = invoices_repo.load_by_ids((invoice_id,), operation=operation)
    invoice = invoice_catalogue.get(invoice_id)
    if invoice is None:
        raise InvoiceLinkError(
            "invoice_id not found in the active profile invoice catalogue",
            context={"invoice_id": invoice_id, "bucket_id": bucket_id},
        )
    if invoice.bucket_id not in (None, bucket_id):
        raise InvoiceLinkError(
            "invoice belongs to a different bucket than the active profile",
            context={
                "invoice_id": invoice_id,
                "command_bucket_id": bucket_id,
                "invoice_bucket_id": invoice.bucket_id or "",
            },
        )

    def invoice_writes(result: InvoiceTransactionLinkResult) -> tuple[SecureObjectWrite, ...]:
        return invoices_repo.guarded_row_writes(
            tuple(invoice_catalogue.invoices.values()), tuple(result.invoices.invoices.values()), operation=operation
        )

    # The link changes one movement: it is read and written by its key,
    # guarded on that row, so no other movement is read or contended with.
    opened = transactions_repo.load_by_ids({transaction_id, transaction_id.strip().lower()}, operation=operation)
    result = _with_supported_payment_status(
        link_invoice_transaction_catalogues(
            invoice_catalogue,
            opened,
            invoice_id=invoice_id,
            transaction_id=transaction_id,
        ),
        invoices_repo,
        transactions_repo,
        bucket_id=bucket_id,
        operation=operation,
    )
    transactions_repo.replace_link_if_current_with_secure_object_writes(
        opened.transactions[result.transaction_id],
        result.transactions.transactions[result.transaction_id],
        (*invoice_writes(result), *extra_writes),
        operation=operation,
    )
    return result


def _with_supported_payment_status(
    result: InvoiceTransactionLinkResult,
    invoices_repo: InvoiceCatalogueCoCommitWriterProtocol,
    transactions_repo: TransactionCatalogueCoCommitWriterProtocol,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> InvoiceTransactionLinkResult:
    """Record on the linked invoice the payment status its payment group now supports.

    The person states the link; what the linked movements then pay of the
    invoice follows from their figures, read across the invoices that share a
    movement with it (one hop, as the invoice read does). A status the
    coverage does not improve on is kept, and an invoice whose devengo rests
    on its collection keeps the status the person stated.
    """
    invoice = result.invoice
    if invoice.operation_date_role is advance_payment_received_role(authority=operation):
        return result
    if not isinstance(transactions_repo, InvoiceCitingMovementsReaderProtocol):
        raise InternalInvariantError("an invoice link needs the ledger's keyed read of the movements citing it")
    pool = dict(read_movements_linked_to(transactions_repo, (invoice,), operation=operation).transactions)
    pool.update(result.transactions.transactions)
    citing = invoices_repo.invoice_ids_citing_transactions(sorted(pool))
    other_ids = {each for ids in citing.values() for each in ids}
    other_ids.update(movement.invoice_id for movement in pool.values() if movement.invoice_id is not None)
    other_ids.discard(invoice.invoice_id)
    others = tuple(
        each
        for each in invoices_repo.load_by_ids(sorted(other_ids), operation=operation).invoices.values()
        if each.bucket_id in (None, bucket_id)
    )
    if others:
        pool.update(read_movements_linked_to(transactions_repo, others, operation=operation).transactions)
        pool.update(result.transactions.transactions)
    supported = linked_payment(
        invoice,
        pool,
        authority=operation,
        sharing={each.invoice_id: each for each in (invoice, *others)},
    ).offer
    if supported is None:
        return result
    updated = Invoice.model_validate({**invoice.model_dump(mode="python"), "payment_status": supported})
    return result.model_copy(
        update={
            "invoice": updated,
            "invoices": InvoiceCatalogue.model_validate(
                {"invoices": {**result.invoices.invoices, updated.invoice_id: updated}}
            ),
        }
    )


def _canonical_transaction_id(catalogue: TransactionCatalogue, transaction_id: str) -> str:
    """Return the catalogue key accepted by transaction services."""
    if transaction_id in catalogue:
        return transaction_id
    normalized = transaction_id.strip().lower()
    if normalized in catalogue:
        return normalized
    raise InvoiceLinkError(
        "transaction not found in catalogue",
        translated_message="application.invoices.linking.errors.transaction_not_found",
        context={"transaction_id": transaction_id},
    )
