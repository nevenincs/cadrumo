"""What one ledger row adds to the business money totals a ledger summary shows."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ...domain.transactions.enums import BUSINESS_BEARING_STATES, TransactionDirection, TransactionLifecycleState
from ...domain.transactions.models import Transaction
from ..aggregation.currency_predicates import effective_eur_amount, is_non_eur_without_conversion

_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class BusinessMoneyContribution:
    """One row's gross EUR income and expense, and whether a foreign amount lacks its euro value."""

    income: Decimal = _ZERO
    expense: Decimal = _ZERO
    unconverted: bool = False


NO_CONTRIBUTION = BusinessMoneyContribution()


def business_money_contribution(transaction: Transaction) -> BusinessMoneyContribution:
    """Return what ``transaction`` adds to the totals of the period its filing date falls in.

    Only an active business or mixed row adds anything. A foreign-currency row
    without a euro value adds no amount and is counted as unconverted instead.
    The amount is the gross euro value, not a registry calculation.
    """
    if transaction.lifecycle_state is not TransactionLifecycleState.ACTIVE:
        return NO_CONTRIBUTION
    if transaction.business_classification not in BUSINESS_BEARING_STATES:
        return NO_CONTRIBUTION
    if is_non_eur_without_conversion(transaction):
        return BusinessMoneyContribution(unconverted=True)
    eur = abs(effective_eur_amount(transaction))
    if transaction.direction is TransactionDirection.INCOMING:
        return BusinessMoneyContribution(income=eur)
    if transaction.direction is TransactionDirection.OUTGOING:
        return BusinessMoneyContribution(expense=eur)
    return NO_CONTRIBUTION


__all__ = ["NO_CONTRIBUTION", "BusinessMoneyContribution", "business_money_contribution"]
