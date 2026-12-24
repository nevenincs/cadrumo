"""What one ledger row adds to the business money totals a ledger summary shows."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

from ...core.decimal.constants import ZERO
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.enums import BUSINESS_BEARING_STATES, TransactionDirection, TransactionLifecycleState
from ...domain.transactions.models import Transaction
from ..aggregation.currency_predicates import effective_eur_amount, is_non_eur_without_conversion

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BusinessMoneyContribution:
    """One row's gross EUR income and expense, and whether a foreign amount lacks its euro value."""

    income: Decimal = ZERO
    expense: Decimal = ZERO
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


@dataclass(frozen=True, slots=True)
class MonthTotals:
    """The money totals of a set of months and the filing fingerprint of each row filed in them."""

    income: Decimal
    expense: Decimal
    unconverted_count: int
    row_count: int
    fingerprints: Mapping[str, str]


class MonthTotalsReader(Protocol):
    """A store that keeps each month's money totals and row fingerprints beside its encrypted rows."""

    def month_totals(
        self, start: date | None = None, end: date | None = None, *, operation: PinnedAuthorityOperation
    ) -> MonthTotals | None:
        """Return the totals of the rows filed in ``[start, end]``; ``None`` when the store does not hold them whole."""
        ...


def _month_aligned(period: Period) -> bool:
    start, end = period.start_date, period.end_date
    return start.day == 1 and (end + timedelta(days=1)).day == 1


def read_month_totals(
    reader: MonthTotalsReader | None, period: Period | None, *, operation: PinnedAuthorityOperation
) -> MonthTotals | None:
    """Return the stored totals of ``period`` (or the whole ledger), decrypting no row.

    ``None`` when there is no reader, when ``period`` does not start and end on
    month edges, or when the store does not hold those months whole; the caller
    then decodes the rows, and a store that falls short is logged.
    """
    if reader is None:
        return None
    if period is not None and not (period.has_date_span() and _month_aligned(period)):
        return None
    totals = (
        reader.month_totals(operation=operation)
        if period is None
        else reader.month_totals(period.start_date, period.end_date, operation=operation)
    )
    if totals is None:
        _LOG.info("ledger money totals read from decoded rows: the stored month totals are not complete")
    return totals


__all__ = [
    "NO_CONTRIBUTION",
    "BusinessMoneyContribution",
    "MonthTotals",
    "MonthTotalsReader",
    "business_money_contribution",
    "read_month_totals",
]
