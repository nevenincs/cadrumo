"""Pure IVA-compensation wallet balance projection for Modelo 303.

Summarises a :class:`IvaCompensationCarryForwardReport` into a balance snapshot.
All logic here is pure: it depends only on :mod:`decimal`, pydantic,
:data:`STRICT_FROZEN_CONFIG`-style strict config, and the sibling carry-forward
records. The repository-backed orchestration that loads stored period states and
builds the report lives in the application layer.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, NonNegativeInt

from ...core.decimal.constants import ZERO
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.iva_compensation_provenance import IvaCompensationStateProvenance
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ..calculations.registry.authority import PinnedAuthorityOperation
from .carry_forward import (
    IvaCompensationCarryForwardLot,
    IvaCompensationCarryForwardReport,
    IvaCompensationExpiryReviewState,
    IvaCompensationPeriodState,
    build_iva_compensation_carry_forward_report,
    iva_compensation_period_sort_key,
)
from .carry_window import resolve_iva_compensation_carry_window_years

type FiledIvaCarryProvenance = Literal[
    IvaCompensationStateProvenance.AEAT_CAPTURE, IvaCompensationStateProvenance.APP_FILING
]


class IvaWalletObservedCarry(BaseModel):
    """Closing carry reported on a filing whose amount exceeds the reconstructed lots."""

    model_config = STRICT_FROZEN_CONFIG
    amount: Decimal = Field(gt=ZERO)
    period: Period
    provenance: FiledIvaCarryProvenance


class IvaWalletBalanceReport(BaseModel):
    """Aggregated IVA compensation carry-forward balance as of a reference year."""

    model_config = STRICT_FROZEN_CONFIG

    as_of_year: FilingYear
    total_balance: Decimal = Field(ge=Decimal("0"))
    active_balance: Decimal = Field(ge=Decimal("0"))
    expired_balance: Decimal = Field(ge=Decimal("0"))
    lot_count: NonNegativeInt
    next_expiry_year: FourDigitYear | None = None
    unallocated_applied_amount: Decimal = Field(ge=Decimal("0"))
    observed_carry: IvaWalletObservedCarry | None = None


def build_iva_wallet_balance_from_history(
    states: tuple[IvaCompensationPeriodState, ...],
    *,
    as_of_year: int,
    operation: PinnedAuthorityOperation,
) -> IvaWalletBalanceReport:
    """Reconstruct dated lots and surface a filed closing amount when they fall short."""
    ordered = sorted(
        (state for state in states if state.filing_year <= as_of_year),
        key=lambda state: (state.filing_year, iva_compensation_period_sort_key(state.period)),
    )
    # Credit carried into the first stored filing predates every dated lot in
    # this history. FIFO can consume it without assigning it a source period.
    opening = _filed_opening_amount(ordered[0]) if ordered else None
    carry_forward = build_iva_compensation_carry_forward_report(
        tuple(ordered), as_of_year=as_of_year, operation=operation, opening_balance=opening
    )
    return build_iva_wallet_balance_report(
        carry_forward, operation=operation, closing_state=ordered[-1] if ordered else None
    )


def _filed_opening_amount(state: IvaCompensationPeriodState) -> Decimal | None:
    pending = state.pending_for_later_amount
    applied = state.applied_amount
    if pending is None or applied is None or state.available_end_amount != pending + state.generated_amount:
        return None
    if state.provenance not in (IvaCompensationStateProvenance.AEAT_CAPTURE, IvaCompensationStateProvenance.APP_FILING):
        return None
    expected_opening = pending + applied
    return expected_opening if state.prior_pending_amount in (None, expected_opening) else None


def _observed_closing_carry(
    state: IvaCompensationPeriodState | None, *, lot_balance: Decimal
) -> IvaWalletObservedCarry | None:
    if state is None or state.available_end_amount <= lot_balance or _filed_opening_amount(state) is None:
        return None
    provenance = state.provenance
    if (
        provenance is IvaCompensationStateProvenance.AEAT_CAPTURE
        or provenance is IvaCompensationStateProvenance.APP_FILING
    ):
        return IvaWalletObservedCarry(amount=state.available_end_amount, period=state.period, provenance=provenance)
    return None


def build_iva_wallet_balance_report(
    carry_forward: IvaCompensationCarryForwardReport,
    *,
    operation: PinnedAuthorityOperation,
    closing_state: IvaCompensationPeriodState | None = None,
) -> IvaWalletBalanceReport:
    """Summarise a carry-forward report into a balance snapshot.

    Total balance is the gross remaining balance across all positive lots.
    Active balance is the portion inside the coarse year-level review window,
    including lots due for review. Expired balance is the portion beyond that
    review window and therefore not usable without separate review.

    Next expiry year is the earliest source-year plus carry-window projection
    among non-expired lots with a non-zero remaining balance. Each lot resolves
    its window from its own period end through the supplied held authority
    operation. None when no non-expired lots with remaining balance exist. This
    year projection is not an exact statutory filing deadline.

    Observed carry is the full closing figure reported on the latest filing.
    It overlaps any reconstructed lots and has no expiry or usability estimate.

    Returns an :class:`IvaWalletBalanceReport`.
    """
    active_lots_with_balance, expired_lots_with_balance = _partition_balance_lots(carry_forward)
    active_balance = _sum_lot_balances(active_lots_with_balance)
    expired_balance = _sum_lot_balances(expired_lots_with_balance)
    total_balance = active_balance + expired_balance

    return IvaWalletBalanceReport(
        as_of_year=carry_forward.as_of_year,
        total_balance=total_balance,
        active_balance=active_balance,
        expired_balance=expired_balance,
        lot_count=len(carry_forward.lots),
        next_expiry_year=_next_expiry_year(active_lots_with_balance, operation=operation),
        unallocated_applied_amount=carry_forward.unallocated_applied_amount,
        observed_carry=_observed_closing_carry(closing_state, lot_balance=total_balance),
    )


def _partition_balance_lots(
    carry_forward: IvaCompensationCarryForwardReport,
) -> tuple[list[IvaCompensationCarryForwardLot], list[IvaCompensationCarryForwardLot]]:
    lots_with_balance = [lot for lot in carry_forward.lots if lot.remaining_amount > Decimal("0")]
    expired_lots = [
        lot
        for lot in lots_with_balance
        if lot.expiry_review_state is IvaCompensationExpiryReviewState.EXPIRED_REVIEW_REQUIRED
    ]
    # Include ACTIVE and EXPIRY_REVIEW_DUE lots. EXPIRED_REVIEW_REQUIRED lots
    # are beyond the coarse year-level review window and require a separate
    # review before inclusion in the active balance.
    active_lots = [
        lot
        for lot in lots_with_balance
        if lot.expiry_review_state is not IvaCompensationExpiryReviewState.EXPIRED_REVIEW_REQUIRED
    ]
    return active_lots, expired_lots


def _sum_lot_balances(lots: Iterable[IvaCompensationCarryForwardLot]) -> Decimal:
    return sum((lot.remaining_amount for lot in lots), Decimal("0"))


def _next_expiry_year(
    lots: Iterable[IvaCompensationCarryForwardLot],
    *,
    operation: PinnedAuthorityOperation,
) -> int | None:
    lot_list = tuple(lots)
    if not lot_list:
        return None
    return min(
        lot.source_filing_year
        + resolve_iva_compensation_carry_window_years(
            effective_date=lot.source_period.end_date,
            operation=operation,
        )
        for lot in lot_list
    )


__all__ = [
    "IvaWalletBalanceReport",
    "build_iva_wallet_balance_from_history",
    "build_iva_wallet_balance_report",
]
