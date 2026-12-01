"""Propose the names the invoice catalogue already holds for a reading's party identifiers."""

from __future__ import annotations

from ...core.identity.tax_id import same_tax_identifier
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.models import Invoice
from ...domain.invoices.party_limits import INVOICE_COUNTERPARTY_NAME_MAX_LENGTH
from .evidence_followup_contracts import KNOWN_PARTY_NAME_SAMPLE_SIZE, EvidenceReviewKnownPartyNamesProjection
from .invoice_draft_records import InvoiceDraft


def known_party_names(
    catalogue: InvoiceCatalogue, draft: InvoiceDraft
) -> EvidenceReviewKnownPartyNamesProjection | None:
    """Return the catalogue's names for each party whose identifier the reading read, or ``None``.

    Core type: :class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`.

    Matching is on the identifier alone, the one fact a reading grounds against
    the page; the name the document printed is left as read. The proposal is a
    suggestion the person accepts in review, never a draft fact.
    """
    invoices = sorted(
        catalogue.invoices.values(),
        key=lambda invoice: (invoice.issued_at, invoice.invoice_id),
        reverse=True,
    )
    supplier = _names_for(invoices, draft.supplier_tax_id)
    customer = _names_for(invoices, draft.customer_tax_id)
    if not supplier and not customer:
        return None
    return EvidenceReviewKnownPartyNamesProjection(supplier=supplier, customer=customer)


def _names_for(invoices: list[Invoice], tax_id: str | None) -> tuple[str, ...]:
    if tax_id is None:
        return ()
    names: list[str] = []
    for invoice in invoices:
        name = invoice.counterparty_name.strip()
        if (
            not name
            or len(name) > INVOICE_COUNTERPARTY_NAME_MAX_LENGTH
            or name in names
            or not same_tax_identifier(invoice.counterparty_tax_id, tax_id)
        ):
            continue
        names.append(name)
        if len(names) == KNOWN_PARTY_NAME_SAMPLE_SIZE:
            break
    return tuple(names)


__all__ = ["known_party_names"]
