"""Whether a ledger movement's invoice document makes it a purchase, read against the invoice it settles."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from ...domain.transactions.classification_effects import holds_purchase_evidence, takes_expense_category

if TYPE_CHECKING:
    from ...domain.invoices.models import Invoice
    from ...domain.iva.schema import InvoiceKind
    from ...domain.transactions.models import Transaction


class InvoiceLookup(Protocol):
    """Find a catalogue invoice by its id."""

    def get(self, invoice_id: str, /) -> Invoice | None:
        """Return the invoice ``invoice_id`` names, or ``None`` when the catalogue holds none."""
        ...


def linked_invoice_kind(transaction: Transaction, invoices: InvoiceLookup) -> InvoiceKind | None:
    """Return the kind of the catalogue invoice ``transaction`` is linked to, or ``None`` when it names none.

    The ledger link stamps the movement's ``invoice_id`` together with the
    invoice's own list of linked movements, so the movement's id is the key.
    """
    if transaction.invoice_id is None:
        return None
    invoice = invoices.get(transaction.invoice_id)
    return None if invoice is None else invoice.kind


def movement_holds_purchase_evidence(transaction: Transaction, invoices: InvoiceLookup) -> bool:
    """Return whether the invoice document a stored movement holds is the evidence of a purchase."""
    return holds_purchase_evidence(
        transaction.direction,
        has_evidence_reference=transaction.purchase_invoice_evidence_id is not None,
        linked_invoice_kind=linked_invoice_kind(transaction, invoices),
    )


def movement_takes_expense_category(transaction: Transaction, invoices: InvoiceLookup) -> bool:
    """Return whether a stored movement reads a spending category: the one answer readiness and the ledger share."""
    return takes_expense_category(
        transaction.direction,
        has_evidence_reference=transaction.purchase_invoice_evidence_id is not None,
        linked_invoice_kind=linked_invoice_kind(transaction, invoices),
    )


__all__ = [
    "InvoiceLookup",
    "linked_invoice_kind",
    "movement_holds_purchase_evidence",
    "movement_takes_expense_category",
]
