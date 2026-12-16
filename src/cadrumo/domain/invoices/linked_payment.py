"""How far the movements linked to an invoice pay it, and the payment status that supports.

A link names a movement as the invoice's payment evidence. The invoice's stored
payment status is the person's statement and no link changes it. This module
reads the links and says what they cover, so a surface can show the coverage
beside the stored status and offer the status the coverage supports as an
explicit change.

A linked movement counts toward the coverage when it flows the way the invoice
is settled, in the invoice's currency, and still carries its own amount. A
movement in another currency has no amount to add without a conversion the
link does not state; a split parent passed its amount to its parts. Each
uncounted movement says why.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from ..transactions.enums import TransactionLifecycleState
from ..transactions.models import Transaction
from .enums import PaymentStatus
from .models import Invoice
from .service import INVOICE_MATCH_TOLERANCE, invoice_settlement, invoice_settling_direction

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource

type PaymentCoverage = Literal["none", "partial", "whole", "exceeds"]
"""What the counted movements pay: nothing, part, all within the link tolerance, or more."""

type UncountedCause = Literal["direction", "currency", "split"]
"""Why a linked movement adds nothing to the coverage."""

#: The stored statuses a coverage may offer to replace. A cancelled invoice is
#: never offered a payment status, and a status the person already set to the
#: one the coverage supports is not offered again.
_PARTIAL_REPLACES = frozenset({PaymentStatus.PENDING, PaymentStatus.OVERDUE})
_WHOLE_REPLACES = frozenset({PaymentStatus.PENDING, PaymentStatus.OVERDUE, PaymentStatus.PARTIALLY_PAID})


@dataclass(frozen=True, slots=True)
class LinkedMovement:
    """One movement linked to the invoice, and whether its amount counts toward the coverage."""

    transaction: Transaction
    uncounted: UncountedCause | None


@dataclass(frozen=True, slots=True)
class LinkedPayment:
    """What the linked movements pay of one invoice, in the invoice's own currency."""

    #: The cash the invoice settles for: its total less any retención withheld.
    settlement: Decimal
    #: The sum of the counted movements' amounts.
    covered: Decimal
    coverage: PaymentCoverage
    #: The payment status the coverage supports and the stored status does not state.
    offer: PaymentStatus | None
    #: Every linked movement found, oldest first.
    movements: tuple[LinkedMovement, ...]
    #: Linked ids no stored movement carries.
    missing: tuple[str, ...]


def _uncounted(transaction: Transaction, invoice: Invoice) -> UncountedCause | None:
    if transaction.direction is not invoice_settling_direction(invoice.kind):
        return "direction"
    if transaction.raw.currency != invoice.currency:
        return "currency"
    if transaction.lifecycle_state is TransactionLifecycleState.SPLIT:
        return "split"
    return None


def _coverage(covered: Decimal, settlement: Decimal) -> PaymentCoverage:
    if covered <= 0:
        return "none"
    if covered < settlement - INVOICE_MATCH_TOLERANCE:
        return "partial"
    if covered > settlement + INVOICE_MATCH_TOLERANCE:
        return "exceeds"
    return "whole"


def _offer(coverage: PaymentCoverage, stored: PaymentStatus) -> PaymentStatus | None:
    if coverage == "partial" and stored in _PARTIAL_REPLACES:
        return PaymentStatus.PARTIALLY_PAID
    if coverage in ("whole", "exceeds") and stored in _WHOLE_REPLACES:
        return PaymentStatus.PAID
    return None


def linked_payment(
    invoice: Invoice, transactions: Mapping[str, Transaction], *, authority: GovernedFactSource
) -> LinkedPayment:
    """Read what the movements linked to ``invoice`` pay of it.

    A link is one fact held by either record: the invoice's
    ``linked_transaction_ids`` or a movement's own ``invoice_id``. Both are
    read, so a link only one side records still counts.
    """
    linked = dict.fromkeys(invoice.linked_transaction_ids)
    for transaction_id, transaction in transactions.items():
        if transaction.invoice_id == invoice.invoice_id:
            linked.setdefault(transaction_id)
    found = [transactions[transaction_id] for transaction_id in linked if transaction_id in transactions]
    found.sort(key=lambda transaction: (transaction.raw.booked_date, transaction.transaction_id))
    movements = tuple(LinkedMovement(transaction=each, uncounted=_uncounted(each, invoice)) for each in found)
    covered = sum((each.transaction.raw.amount for each in movements if each.uncounted is None), Decimal(0))
    settlement = invoice_settlement(invoice, authority=authority)
    coverage = _coverage(covered, settlement)
    return LinkedPayment(
        settlement=settlement,
        covered=covered,
        coverage=coverage,
        offer=_offer(coverage, invoice.payment_status),
        movements=movements,
        missing=tuple(transaction_id for transaction_id in linked if transaction_id not in transactions),
    )


__all__ = [
    "LinkedMovement",
    "LinkedPayment",
    "PaymentCoverage",
    "UncountedCause",
    "linked_payment",
]
