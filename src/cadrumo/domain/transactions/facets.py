"""The closed facts of a ledger transaction a listing selects rows by.

A listing that keeps the rows of one review status, classification,
direction, own account or group asks the same question of every row. These
are the single owners of each answer, so the keyed index that records them
and the filter that reads a decrypted row cannot disagree.

See Also:
    :class:`~domain.transactions.models.Transaction`
        Ledger row whose facts these read.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from .enums import BusinessClassification, is_classified

if TYPE_CHECKING:  # pragma: no cover — typing-only import
    from collections.abc import Mapping

    from .models import Transaction

__all__ = ["TransactionFacet", "transaction_facets", "transaction_review_status"]


class TransactionFacet(StrEnum):
    """A fact of a transaction that a listing keeps rows by."""

    STATUS = "status"
    CLASSIFICATION = "classification"
    DIRECTION = "direction"
    ACCOUNT = "account"
    GROUP = "group"


def transaction_review_status(transaction: Transaction) -> str:
    """Return the review status token of one transaction: pending, reviewed, skipped or excluded."""
    if transaction.business_classification is BusinessClassification.SKIPPED_BY_RULE:
        return "skipped"
    if transaction.business_classification is BusinessClassification.REVIEWED_EXCLUDED:
        return "excluded"
    if is_classified(transaction.business_classification):
        return "reviewed"
    return "pending"


def transaction_facets(transaction: Transaction) -> Mapping[TransactionFacet, str | None]:
    """Return every facet of ``transaction``; ``None`` where the row states no own account or no group."""
    return {
        TransactionFacet.STATUS: transaction_review_status(transaction),
        TransactionFacet.CLASSIFICATION: transaction.business_classification.value,
        TransactionFacet.DIRECTION: transaction.direction.value,
        TransactionFacet.ACCOUNT: transaction.own_account_id,
        TransactionFacet.GROUP: transaction.group_label,
    }
