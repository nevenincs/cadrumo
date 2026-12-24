"""Purchases whose spending category says LIVA art. 20 exempts them, and what the row itself says."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from pydantic import BaseModel, Field

from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.iva_category_catalogue import registry_category_projection
from ...domain.categories.iva_hint import resolve_iva_deductibility_hint_catalogue
from ...domain.categories.profile import CategoryProfile
from ...domain.categories.registry import resolve_category_profile
from ...domain.categories.spending_category_catalogue import require_spending_category
from ...domain.iva.schema import IvaCategory
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.models import Transaction
from .business_proportion import business_proportion
from .named_movement import NamedMovement


class ExemptCategoryPurchase(BaseModel):
    """One purchase without cuota that its spending category, or its own article, reads as exempt."""

    model_config = STRICT_FROZEN_CONFIG

    record_ref: str = Field(min_length=1, max_length=256)
    """The record that declares it: ``transaction:<id>``, or ``invoice:<id>`` when an invoice does."""
    transaction_id: str = Field(min_length=1, max_length=128)
    movement: NamedMovement
    operation_date: date
    iva_category: IvaCategory
    """The IVA category the row states, which decides the box whatever the spending category says."""
    insurance: bool
    """Whether it is an insurance operation, whose premium alone is the amount declared."""
    surcharges_apart: bool
    """Whether the record states an amount not subject to IVA beside it, as a receipt's taxes and surcharges are."""


def stated_category_profile(
    transaction: Transaction, *, year: int, operation: PinnedAuthorityOperation
) -> CategoryProfile | None:
    """Return the profile of the row's spending category, or ``None`` when it states no declared one."""
    if transaction.category_id is None:
        return None
    try:
        category = require_spending_category(
            transaction.category_id, effective_date=date(year, 12, 31), authority=operation
        )
    except RegistryValidationError:
        return None
    return resolve_category_profile(category, year, operation=operation)


def split_groups_with_an_amount_not_subject(
    transactions: Iterable[Transaction], *, operation: PinnedAuthorityOperation
) -> frozenset[str]:
    """Return the split payments that hold a part not subject to IVA beside a part that is.

    A person separates the insurance tax and the surcharges of a receipt from
    its premium by splitting the payment that settled both.
    """
    parts: defaultdict[str, set[bool]] = defaultdict(set)
    for transaction in transactions:
        if transaction.split_lineage is None or transaction.iva_category is None:
            continue
        outside = registry_category_projection(
            "received_outside_iva_scope",
            effective_date=transaction_operation_date(transaction),
            authority=operation,
        )
        parts[transaction.split_lineage.split_group_id].add(transaction.iva_category in outside)
    return frozenset(group for group, kinds in parts.items() if len(kinds) > 1)


def exempt_category_purchase(
    transaction: Transaction,
    *,
    record_ref: str,
    surcharges_apart: bool,
    year: int,
    operation: PinnedAuthorityOperation,
) -> ExemptCategoryPurchase | None:
    """Return the row as a purchase its spending category or its own article reads as exempt, else ``None``.

    A row that states no IVA category is named as uncategorised elsewhere, and
    one bearing a tipo, cuota or recargo was taxed whatever its spending
    category usually is, so neither is read here. The article the row states
    decides whether it is insurance; without one, the category's usual article does.
    """
    if transaction.direction is not TransactionDirection.OUTGOING or transaction.iva_category is None:
        return None
    if any((transaction.iva_rate, transaction.iva_amount, transaction.recargo_amount)):
        return None
    share = business_proportion(transaction.business_classification, transaction.business_pct)
    if share is None or share == 0:
        return None
    hints = resolve_iva_deductibility_hint_catalogue(effective_date=date(year, 12, 31), authority=operation)
    profile = stated_category_profile(transaction, year=year, operation=operation)
    article = transaction.exemption_article
    if article is None and profile is not None:
        article = profile.iva_exemption_article
    usually_exempt = profile is not None and profile.iva_hint in hints.exempt_hints
    if not usually_exempt and transaction.exemption_article is None:
        return None
    return ExemptCategoryPurchase(
        record_ref=record_ref,
        transaction_id=transaction.transaction_id,
        movement=NamedMovement.of(transaction),
        operation_date=transaction_operation_date(transaction),
        iva_category=transaction.iva_category,
        insurance=article == hints.insurance_exemption_article,
        surcharges_apart=surcharges_apart,
    )


__all__ = [
    "ExemptCategoryPurchase",
    "exempt_category_purchase",
    "split_groups_with_an_amount_not_subject",
    "stated_category_profile",
]
