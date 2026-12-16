"""What a public payee named on a movement offers for classifying it.

An imported debit to the Tesorería General de la Seguridad Social is the
autónomo's RETA cuota in the ordinary case. The registry names such public
payees; a movement still waiting for its classification, with no spending
category stated, whose counterparty names one is offered that payee's
classification and category for the person to accept, edit or reject through
the classify command. Nothing is applied here: a classification rule the person
wrote has already classified the movement, and a category already on it wins.

A movement dated before the supported filing years is still a record the
ledger lists. Its payees are read on its own date as a backward projection,
exactly as the row's own validation reads its vocabulary; no filing reads
through the offer, and accepting it validates the row again on that date.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...domain.calculations.registry.facts.resolution import reading_dated_facts_below_support
from ...domain.categories.public_payee import DatedPublicPayees, recognised_public_payee
from ...domain.categories.spending_category import SpendingCategory
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.models import Transaction
from ..review.filter import LedgerReviewStatus
from .review_projection import ledger_transaction_review_status


@dataclass(frozen=True, slots=True)
class PublicPayeeClassification:
    """The classification and category a recognised public payee offers a movement."""

    payee: str
    offered: BusinessClassification
    category: SpendingCategory


def public_payee_classification(
    transaction: Transaction, *, payees: DatedPublicPayees
) -> PublicPayeeClassification | None:
    """Return what the public payee ``transaction`` names offers it; ``None`` when it names none or is decided.

    ``payees`` reads every date of one listing, inside the backward projection
    below, so a page resolves each date's payees once.
    """
    if (
        transaction.category_id is not None
        or ledger_transaction_review_status(transaction) is not LedgerReviewStatus.PENDING
    ):
        return None
    with reading_dated_facts_below_support():
        payee = recognised_public_payee(
            transaction.raw.counterparty,
            transaction.direction,
            effective_date=transaction_operation_date(transaction),
            payees=payees,
        )
    if payee is None:
        return None
    return PublicPayeeClassification(payee=payee.token, offered=payee.classification, category=payee.category)


__all__ = ["PublicPayeeClassification", "public_payee_classification"]
