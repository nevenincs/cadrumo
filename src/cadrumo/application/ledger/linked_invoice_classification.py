"""What the invoice a movement is linked to says about classifying the movement.

A link makes the movement the invoice's payment evidence; it does not classify
the movement. A movement still waiting for its classification is told what its
invoice implies: the collection of an invoice the taxpayer issued is income of
the activity, so the business classification is offered for the person to
apply. A payment of a received invoice is not offered one, because only the
person knows which share of the purchase serves the activity. A movement that
flows against its invoice, such as a refund, is classified by the person too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ...domain.invoices.service import invoice_settling_direction
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.models import Transaction
from ..review.filter import LedgerReviewStatus
from .linked_invoice_kind import InvoiceLookup
from .review_projection import ledger_transaction_review_status

type LinkedInvoiceClassificationCause = Literal["issued_invoice_collected", "received_invoice_share", "flow_differs"]
"""Why a linked movement is offered a classification, or why it still needs the person's."""


@dataclass(frozen=True, slots=True)
class LinkedInvoiceClassification:
    """The linked invoice's bearing on an unclassified movement."""

    invoice_id: str
    invoice_number: str
    invoice_kind: InvoiceKind
    cause: LinkedInvoiceClassificationCause
    #: The classification the invoice implies, offered for the person to apply; ``None`` when it implies none.
    offered: BusinessClassification | None


def linked_invoice_classification(
    transaction: Transaction, invoices: InvoiceLookup
) -> LinkedInvoiceClassification | None:
    """Return what the linked invoice says about classifying ``transaction``.

    ``None`` when the movement is linked to no stored invoice or no longer
    waits for a classification.
    """
    if (
        transaction.invoice_id is None
        or ledger_transaction_review_status(transaction) is not LedgerReviewStatus.PENDING
    ):
        return None
    invoice = invoices.get(transaction.invoice_id)
    if invoice is None:
        return None
    cause: LinkedInvoiceClassificationCause
    if transaction.direction is not invoice_settling_direction(invoice.kind):
        cause = "flow_differs"
    elif invoice.kind is InvoiceKind.ISSUED:
        cause = "issued_invoice_collected"
    else:
        cause = "received_invoice_share"
    return LinkedInvoiceClassification(
        invoice_id=invoice.invoice_id,
        invoice_number=invoice.invoice_number,
        invoice_kind=invoice.kind,
        cause=cause,
        offered=BusinessClassification.BUSINESS if cause == "issued_invoice_collected" else None,
    )


__all__ = ["LinkedInvoiceClassification", "LinkedInvoiceClassificationCause", "linked_invoice_classification"]
