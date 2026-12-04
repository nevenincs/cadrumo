"""IVA wallet payload schemas split from the main modelo registry.

These strict :class:`~core.json_contract.OutputSchema` subclasses are
referenced as deferred public schema targets by production-authored CommandSpec and
imported directly by the IVA wallet CLI. The application/calculations facade remains
authoritative for wallet balance queries; the application/modelo facade remains
authoritative for seed and override behavior. This module only pins the JSON
transport shapes.

See Also:
    :mod:`~entrypoints.cli.modelo_iva_wallet_commands`
        Typer command group that emits these payload classes.
    :func:`~application.calculations.iva_wallet_balance.query_iva_wallet_balance`
        Application query that supplies :class:`IvaWalletBalanceResult`.
    :func:`~application.modelo.iva_wallet_seed.seed_iva_compensation_period_for_bucket`
        Seed service projected by :class:`IvaWalletSeedResult`.
    :func:`~application.modelo.iva_wallet_seed.record_iva_compensation_override_for_bucket`
        Override recorder projected by :class:`IvaWalletOverrideResult`.
    :class:`~domain.iva_compensation.balance.IvaWalletBalanceReport`
        Domain balance summary converted into the balance payload.
    :class:`~domain.iva_compensation.carry_forward.IvaCompensationPeriodState`
        Persisted period-state record returned by seed operations.
    :class:`~domain.iva_compensation.reconciliation.IvaCompensationReconciliationDecision`
        Persisted wallet-authority decision returned by override operations.
"""

from __future__ import annotations

from pydantic import Field, NonNegativeInt, field_validator

from ...application.modelo.iva_wallet_balance_operation import IvaWalletObservedCarryProjection
from ...core.decimal.grammar import is_non_negative_canonical_decimal
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.iva_compensation_provenance import IvaCompensationStateProvenance
from ...core.json_contract import OutputSchema
from ...core.period import Period


class IvaWalletBalanceResult(OutputSchema):
    """IVA compensation carry-forward wallet balance.

    Every field mirrors the constraint the canonical
    :class:`~domain.iva_compensation.balance.IvaWalletBalanceReport` already enforces.
    Redeclared as free strings and unbounded primitives this payload accepted
    balance claims the domain report refuses -- a 1900 reference year, a
    negative or ``NaN`` balance, a negative lot count -- and emitted them at the
    operator-facing boundary, which is the one surface a reader has no way to
    check against the domain.

    The amounts stay wire strings, matching every other amount-bearing CLI
    payload, but are validated through the canonical decimal grammar rather
    than accepted as arbitrary text.
    """

    operation: str = "modelo.iva_wallet.balance"
    as_of_year: FilingYear
    total_balance: str
    active_balance: str
    expired_balance: str
    lot_count: NonNegativeInt
    next_expiry_year: FourDigitYear | None = None
    unallocated_applied_amount: str
    observed_carry: IvaWalletObservedCarryProjection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @field_validator("total_balance", "active_balance", "expired_balance", "unallocated_applied_amount")
    @classmethod
    @pydantic_validation_boundary
    def _is_a_non_negative_canonical_amount(cls, value: str) -> str:
        """Refuse an amount the canonical balance report could never have produced.

        ``signed=False`` rejects a negative amount, and the canonical grammar
        rejects ``NaN``, ``Infinity`` and free text, so the wire carries only
        amounts the domain report's ``ge=0`` Decimal fields admit.
        """
        if not is_non_negative_canonical_decimal(value):
            raise ValueError(f"amount must be a non-negative canonical decimal, got {value!r}")
        return value


class IvaWalletSeedResult(OutputSchema):
    """IVA compensation period seed confirmation."""

    operation: str = "modelo.iva_wallet.seed"
    filing_year: int
    period: Period
    taxpayer_nif: str
    amount: str
    provenance: IvaCompensationStateProvenance
    register_status: str | None = None


class IvaWalletOverrideResult(OutputSchema):
    """IVA compensation taxpayer-override decision confirmation.

    Records the explicit taxpayer override that releases the Modelo 303
    cross-period compensacion carry the reconciliation gate refuses to auto-apply
    without live AEAT wallet evidence. ``selected_authority`` is
    ``taxpayer_override`` and ``divergence`` is ``override``; ``reason`` and
    ``evidence_locator`` carry the mandatory provenance. The override unblocks
    the carry CALCULATION only - it does not satisfy the dependent period's
    official-evidence verify gate.
    """

    operation: str = "modelo.iva_wallet.override"
    filing_year: int
    period: Period
    taxpayer_nif: str
    amount: str
    reason: str
    evidence_locator: str
    selected_authority: str
    divergence: str
