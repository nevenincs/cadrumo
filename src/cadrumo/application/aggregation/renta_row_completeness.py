"""What a business movement lacks to enter a Renta declaration, shared by its income and expense ledgers.

Modelo 100 and Modelo 130 take a movement only when it is categorised, its own
amounts agree and it states the figures a return reads. A movement short of that
is left out and named, by the rule Modelo 303 and 390 apply to the same row.
"""

from __future__ import annotations

from typing import NamedTuple

from ...core.i18n.render import tr
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.transactions.amount_consistency import amount_inconsistency
from ...domain.transactions.models import Transaction
from . import shared_issue_reasons
from .iva_ledger import IvaLedgerAggregationIssueReason
from .iva_ledger_classification import is_uncategorised_iva_candidate, iva_ledger_missing_fact_reasons


class RentaRowGap(NamedTuple):
    """Why a movement is incomplete for a Renta declaration."""

    reason: str
    detail: str
    inconsistent_field: str | None = None


def renta_row_gap(transaction: Transaction, *, base_known: bool, authority: GovernedFactSource) -> RentaRowGap | None:
    """Return the first thing the movement lacks, or ``None`` when it is complete.

    ``base_known`` says the base imponible comes from elsewhere, as the invoice
    the movement pays, or that none exists.
    """
    inconsistency = amount_inconsistency(transaction, authority=authority)
    if inconsistency is not None:
        return RentaRowGap(
            shared_issue_reasons.INCONSISTENT_AMOUNTS,
            tr(inconsistency.locale_key, **inconsistency.context),
            inconsistency.field,
        )
    if base_known or IvaLedgerAggregationIssueReason.MISSING_TAXABLE_BASE not in iva_ledger_missing_fact_reasons(
        transaction, operation=authority
    ):
        return None
    if is_uncategorised_iva_candidate(transaction):
        return RentaRowGap(shared_issue_reasons.UNCATEGORISED_MOVEMENT, "the row states no IVA treatment")
    return RentaRowGap(shared_issue_reasons.MISSING_TAXABLE_BASE, "the row states no base imponible")


__all__ = ["RentaRowGap", "renta_row_gap"]
