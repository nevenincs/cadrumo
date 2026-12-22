"""Shared issue-reason strings for ledger aggregators.

Several aggregator pipelines (IVA, Modelo 100 Renta expense, M130 income, and
M130 gasto) emit traceable rejection issues for rows the upstream catalogue
could not classify. The reason vocabularies still diverge by domain, but five
upstream filter rejections converge:

- A direction the ledger cannot project.
- A currency outside the EUR-only scope.
- A row whose ``business_classification`` lifecycle state is
  unclassified.
- A row flagged ``PERSONAL`` rather than business.
- A row whose date falls outside the requested period.

Both ledgers spell those five rejections identically so cross-ledger
tooling, locale lookup, and downstream reporting can group them under
one key. The two enums survive natively in their respective
modules; this file is the single source of truth for the shared
strings.

The annual Modelo 100 expense pipeline and the Modelo 130 gasto pipeline both
evaluate a row through its category's proportionality rule, so the
refusals that evaluation can raise are spelled once here as well. Some of them
ask the operator for a specific fact and carry the evaluator's own refusal
token; every other refusal is ``INELIGIBLE_DEDUCTIBILITY``.
"""

from __future__ import annotations

from typing import Final

from ...domain.renta.ledger_expenses import RentaDeductibilityRefusal
from ...domain.transactions.enums import BusinessClassification

UNSUPPORTED_DIRECTION: Final[str] = "unsupported_direction"
UNSUPPORTED_CURRENCY: Final[str] = "unsupported_currency"
UNCLASSIFIED_BUSINESS_STATE: Final[str] = "unclassified_business_state"
PERSONAL_TRANSACTION: Final[str] = "personal_transaction"
OUTSIDE_PERIOD: Final[str] = "outside_period"
UNCATEGORISED_MOVEMENT: Final[str] = "uncategorised_movement"
INCONSISTENT_AMOUNTS: Final[str] = "inconsistent_amounts"
MISSING_TAXABLE_BASE: Final[str] = "missing_taxable_base"
MISSING_CATEGORY: Final[str] = "missing_category"
UNKNOWN_CATEGORY: Final[str] = "unknown_category"
MISSING_CATEGORY_PROFILE: Final[str] = "missing_category_profile"
REGION_UNDECLARED_FOR_OVERRIDE: Final[str] = "region_undeclared_for_override"
INVALID_LEDGER_FACT: Final[str] = "invalid_ledger_fact"
INELIGIBLE_DEDUCTIBILITY: Final[str] = "ineligible_deductibility"
EXCLUSIVE_USE_REQUIRED: Final[str] = RentaDeductibilityRefusal.EXCLUSIVE_USE_REQUIRED.value
MISSING_OWNERSHIP_SHARE: Final[str] = RentaDeductibilityRefusal.MISSING_OWNERSHIP_SHARE.value
MISSING_USAGE_RATIO: Final[str] = RentaDeductibilityRefusal.MISSING_USAGE_RATIO.value


def business_state_issue_reason(classification: BusinessClassification) -> str:
    """Return the shared rejection for a row with no business attribution to read."""
    if classification is BusinessClassification.PERSONAL:
        return PERSONAL_TRANSACTION
    return UNCLASSIFIED_BUSINESS_STATE


__all__ = [
    "EXCLUSIVE_USE_REQUIRED",
    "INCONSISTENT_AMOUNTS",
    "INELIGIBLE_DEDUCTIBILITY",
    "INVALID_LEDGER_FACT",
    "MISSING_CATEGORY",
    "MISSING_CATEGORY_PROFILE",
    "MISSING_OWNERSHIP_SHARE",
    "MISSING_TAXABLE_BASE",
    "MISSING_USAGE_RATIO",
    "OUTSIDE_PERIOD",
    "PERSONAL_TRANSACTION",
    "REGION_UNDECLARED_FOR_OVERRIDE",
    "UNCATEGORISED_MOVEMENT",
    "UNCLASSIFIED_BUSINESS_STATE",
    "UNKNOWN_CATEGORY",
    "UNSUPPORTED_CURRENCY",
    "UNSUPPORTED_DIRECTION",
    "business_state_issue_reason",
]
