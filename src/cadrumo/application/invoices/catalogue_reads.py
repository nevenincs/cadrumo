"""Repository-backed invoice link-consistency query.

:func:`verify_invoice_repository_links` compares the invoice catalogue with
the movements the caller read for the question, because a one-sided link is
only meaningful across the pair. A caller that already holds the invoice
catalogue passes it instead of having it read again; that catalogue is the
:class:`InvoiceCatalogue`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.service import LinkInconsistency, verify_link_consistency
from .catalogue_reads_ports import InvoiceCatalogueReadPorts

if TYPE_CHECKING:
    from ...domain.invoices.catalogue import InvoiceCatalogue
    from ...domain.transactions.models import TransactionCatalogue


def verify_invoice_repository_links(
    *,
    ports: InvoiceCatalogueReadPorts,
    transactions: TransactionCatalogue,
    invoices: InvoiceCatalogue | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[LinkInconsistency, ...]:
    """Return the one-sided invoice/transaction links among ``transactions`` and the invoices.

    ``transactions`` are the movements the question concerns: a link is found
    only where its movement is among them, so a caller checking every invoice
    passes the movements those invoices name and those citing them, read by
    key, beside the rows of its period. ``invoices`` must be the whole
    catalogue as :meth:`InvoiceCatalogueReader.load` returns it; omitted, it
    is read here.

    Core types: :class:`~cadrumo.domain.transactions.models.TransactionCatalogue` and
    :class:`InvoiceCatalogue`.
    """
    return verify_link_consistency(
        invoices if invoices is not None else ports.invoice_reader.load(operation=operation),
        transactions,
    )
