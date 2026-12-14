"""IVA compensation reconciliation decision data models.

The live AEAT wallet is external state. Local Modelo 303 recurrence is
internal reconstruction. These pure typed records describe the evidence
sources, the explicit taxpayer override, and the effective binding
decision consumed by Modelo 303 calculation. They carry no adapter or
application coupling: the orchestration that produces them from live
wallet observations and prior-filing recurrence stays in the
application layer.

The :class:`IvaCompensationReconciliationDecision` model encodes the
regulatory invariant relating ``selected_authority`` to
``selected_amount`` and the blocked-wallet refusal in its
``model_validator``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal, Protocol, Self, runtime_checkable

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.clock import MADRID_TZ, now
from ...core.time.utc import UtcInstant
from ..calculations.registry.form_codes import form_for_role
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.schema_references import RegistrySnapshotRef
from .errors import IvaCompensationReconciliationInputError, IvaWalletReconciliationError

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource

DEFAULT_MAX_WALLET_AGE_DAYS: Final[int] = 31
_FILED_HISTORY_OBSERVATION: Final = "filed_history_observation"
LOCAL_CALCULATION_SOURCE_KIND: Final = "local_calculation"
"""The source kind of a prior Modelo 303 the taxpayer calculated here and has not filed."""
_REGISTRY_DERIVED_AUTHORITY_SOURCE_KINDS: Final[frozenset[str]] = frozenset(
    {_FILED_HISTORY_OBSERVATION, "local_recurrence", LOCAL_CALCULATION_SOURCE_KIND}
)
_AEAT_FILED_HISTORY_SOURCE_KINDS: Final[frozenset[str]] = frozenset(
    {
        "aeat_sede_justificante",
        "aeat_sede_iva_compensation_history",
        _FILED_HISTORY_OBSERVATION,
    },
)

type IvaCompensationAuthority = Literal[
    "aeat_wallet",
    "taxpayer_override",
    "filed_history",
    "local_recurrence",
    "local_calculation",
    "missing",
]
type IvaCompensationAuthorityKind = Literal[
    "aeat_wallet",
    "local_recurrence",
    "filed_history_observation",
    "local_calculation",
    "taxpayer_override",
]
type IvaCompensationDivergence = Literal[
    "match",
    "wallet_only",
    "wallet_higher",
    "wallet_lower",
    "wallet_missing",
    "filed_history_only",
    "wallet_stale",
    "override",
    "first_period_zero",
    "filed_history_zero",
    "local_recurrence_zero",
    "local_calculation_only",
    "missing",
]


class IvaCompensationDecisionReason(StrEnum):
    """Locale-neutral identity explaining an IVA compensation decision."""

    TAXPAYER_OVERRIDE = "taxpayer_override"
    FIRST_PERIOD_ZERO_AEAT_WALLET = "first_period_zero_aeat_wallet"
    FIRST_PERIOD_ZERO_ACTIVITY_START_UNCONTRASTED = "first_period_zero_activity_start_uncontrasted"
    FIRST_PERIOD_ZERO_LOCAL_RECURRENCE = "first_period_zero_local_recurrence"
    LOCAL_EVIDENCE_UNREADABLE = "local_evidence_unreadable"
    NO_USABLE_AUTHORITY = "no_usable_authority"
    FILED_HISTORY_ZERO = "filed_history_zero"
    FILED_HISTORY_REQUIRES_OVERRIDE = "filed_history_requires_override"
    LOCAL_RECURRENCE_ZERO = "local_recurrence_zero"
    LOCAL_RECURRENCE_REQUIRES_OVERRIDE = "local_recurrence_requires_override"
    STALE_WALLET_NO_LOCAL_RECURRENCE = "stale_wallet_no_local_recurrence"
    STALE_WALLET_LOCAL_RECURRENCE_REQUIRES_OVERRIDE = "stale_wallet_local_recurrence_requires_override"
    WALLET_LOCAL_RECURRENCE_DIVERGENCE = "wallet_local_recurrence_divergence"
    AEAT_WALLET_VALIDATED = "aeat_wallet_validated"
    AEAT_WALLET_UNCROSSCHECKED = "aeat_wallet_uncrosschecked"
    CALLER_ZERO_MATCHES_LOCAL_AUTHORITY = "caller_zero_matches_local_authority"
    LOCAL_CALCULATION_CALCULATION_GRADE = "local_calculation_calculation_grade"
    LOCAL_CALCULATION_REFUND_UNDECIDED = "local_calculation_refund_undecided"
    LOCAL_CALCULATION_REDEME_UNSTATED = "local_calculation_redeme_unstated"


LOCAL_CALCULATION_REFUSALS: Final[frozenset[IvaCompensationDecisionReason]] = frozenset(
    {
        IvaCompensationDecisionReason.LOCAL_CALCULATION_REFUND_UNDECIDED,
        IvaCompensationDecisionReason.LOCAL_CALCULATION_REDEME_UNSTATED,
    }
)
"""Why a calculated, unfiled prior credit cannot be carried: the law leaves its refund open.

LIVA art. 115 lets the year's last period, and every period of a REDEME
filer, choose a refund instead of compensation; an unfiled calculation has
made no choice, so its credit is not carried. An unstated REDEME inscription
leaves the same question unanswered.
"""


class IvaCompensationOverride(BaseModel):
    """Explicit taxpayer override for Modelo 303 prior compensation."""

    model_config = STRICT_FROZEN_CONFIG

    amount: Decimal = Field(ge=Decimal("0"))
    operator_explanation: str = Field(min_length=1, max_length=1024)
    evidence_locator: str = Field(min_length=1, max_length=1024)
    recorded_at: UtcInstant


class IvaCompensationAuthoritySource(BaseModel):
    """One evidence source considered by an IVA compensation decision."""

    model_config = STRICT_FROZEN_CONFIG

    source_kind: IvaCompensationAuthorityKind
    amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    source_locator: str = Field(min_length=1, max_length=1024)
    captured_at: UtcInstant | None = None
    source_modelo: str | None = Field(default=None, min_length=1, max_length=16)
    source_filing_year: FilingYear | None = None
    source_periods: tuple[Period, ...] = ()
    registry_snapshot_refs: tuple[RegistrySnapshotRef, ...]
    source_period_outside_support: bool = Field(
        default=False,
        description=(
            "True only on a local recurrence that carries the balance the person stated "
            "for the period just before the support floor, as the support envelope "
            "decided when the source was read. No edition is selected for that period, "
            "so the source has no registry coordinate; every other registry-derived "
            "source names its period's exact coordinates."
        ),
    )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _source_period_years_match(self) -> IvaCompensationAuthoritySource:
        if not self.source_periods:
            _validate_empty_authority_source_periods(self)
            return self
        _require_authority_source_filing_year(self)
        _require_authority_source_period_years(self)
        if self.source_kind not in _REGISTRY_DERIVED_AUTHORITY_SOURCE_KINDS:
            _require_no_authority_source_coordinates(self)
            return self
        _require_registry_authority_source_coordinates(self)
        return self


class IvaCompensationReconciliationDecision(BaseModel):
    """Effective prior-compensation binding decision for Modelo 303.

    This record is persisted and replayed by calculation. A live wallet
    fetch creates evidence; this decision says whether that evidence can
    safely drive the binding or whether review is required.
    """

    model_config = STRICT_FROZEN_CONFIG

    taxpayer_nif: str = Field(min_length=1, max_length=32)
    target_year: FilingYear
    target_period: Period
    target_registry_snapshot_ref: RegistrySnapshotRef
    source_registry_snapshot_refs: tuple[RegistrySnapshotRef, ...]
    selected_authority: IvaCompensationAuthority
    selected_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    wallet_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    local_recurrence_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    override_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    divergence: IvaCompensationDivergence
    blocked: bool
    stale_wallet: bool
    reason_identity: IvaCompensationDecisionReason
    operator_explanation: str | None = Field(default=None, min_length=1, max_length=1024)
    #: Whether the caller found a prior local record and could not read it as
    #: prior-compensation evidence. Both that situation and a genuinely absent
    #: record leave every other field on this model identical -- same
    #: divergence, same absent amounts, same blocked -- so without this the
    #: difference exists only inside ``reason``'s free text and no consumer can
    #: key on it. A refusal that wants to tell an operator which one happened
    #: has nothing else to read.
    local_evidence_found_but_unusable: bool = False
    wallet_captured_at: UtcInstant | None = None
    authority_sources: tuple[IvaCompensationAuthoritySource, ...] = ()
    decided_at: UtcInstant

    @field_validator("reason_identity", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_reason_identity(cls, value: object) -> IvaCompensationDecisionReason:
        """Parse encrypted JSON and direct construction into the closed identity."""
        return IvaCompensationDecisionReason(value)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_selected_amount(self) -> IvaCompensationReconciliationDecision:
        _validate_reconciliation_target_and_amount(self)
        _validate_reconciliation_blocked_authority(self)
        _validate_reconciliation_operator_explanation(self)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate target form role against ``authority``."""
        selected = require_explicit_authority(authority, subject="IVA compensation reconciliation decision")
        if self.target_registry_snapshot_ref.modelo != form_for_role("iva.periodic", authority=selected):
            raise ValueError("target_registry_snapshot_ref must match the Modelo 303 decision target")
        return self


def validate_iva_compensation_reconciliation_decision(
    decision: IvaCompensationReconciliationDecision,
    *,
    authority: GovernedFactSource,
) -> IvaCompensationReconciliationDecision:
    """Validate an :class:`IvaCompensationReconciliationDecision` against ``authority``."""
    return validate_governed_model(decision, authority=authority)


def create_iva_compensation_reconciliation_decision(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> IvaCompensationReconciliationDecision:
    """Construct and govern-validate an :class:`IvaCompensationReconciliationDecision`."""
    return load_governed_model(IvaCompensationReconciliationDecision, fields, authority=authority)


def load_iva_compensation_reconciliation_decision(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> IvaCompensationReconciliationDecision:
    """Decode and govern-validate an :class:`IvaCompensationReconciliationDecision` from raw data."""
    return load_governed_model(IvaCompensationReconciliationDecision, data, authority=authority, strict=strict)


def load_iva_compensation_reconciliation_decision_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> IvaCompensationReconciliationDecision:
    """Decode and govern-validate an :class:`IvaCompensationReconciliationDecision` from JSON."""
    return load_governed_model_json(IvaCompensationReconciliationDecision, payload, authority=authority, strict=strict)


def _validate_empty_authority_source_periods(source: IvaCompensationAuthoritySource) -> None:
    if source.source_period_outside_support:
        raise ValueError("a source outside the support envelope names the one period it carries")
    if source.source_kind in _REGISTRY_DERIVED_AUTHORITY_SOURCE_KINDS:
        raise ValueError("registry-derived authority sources require source periods and coordinates")
    _require_no_authority_source_coordinates(source)


def _require_authority_source_filing_year(source: IvaCompensationAuthoritySource) -> None:
    if source.source_filing_year is None:
        raise ValueError("source_filing_year is required when source_periods are present")


def _require_authority_source_period_years(source: IvaCompensationAuthoritySource) -> None:
    if any(period.filing_year != source.source_filing_year for period in source.source_periods):
        raise ValueError("source_periods filing_year values must match source_filing_year")


def _require_no_authority_source_coordinates(source: IvaCompensationAuthoritySource) -> None:
    if source.registry_snapshot_refs:
        raise ValueError("non-registry authority sources cannot carry registry coordinates")
    if source.source_period_outside_support:
        raise ValueError("only a local recurrence may carry a period outside the support envelope")


def _require_registry_authority_source_coordinates(source: IvaCompensationAuthoritySource) -> None:
    if source.source_modelo is None:
        raise ValueError("registry-derived authority sources require source_modelo")
    if source.source_period_outside_support:
        _require_stated_boundary_source_shape(source)
        return
    expected_coordinates = {
        (source.source_modelo, source.source_filing_year, period.registry_token) for period in source.source_periods
    }
    actual_coordinates = {(ref.modelo, ref.modelo_year, ref.period) for ref in source.registry_snapshot_refs}
    if actual_coordinates != expected_coordinates:
        raise ValueError("registry-derived authority source coordinates must exactly match its source periods")


def _require_stated_boundary_source_shape(source: IvaCompensationAuthoritySource) -> None:
    """A balance stated for the period before the support floor: one period, no coordinate."""
    if source.source_kind != "local_recurrence":
        raise ValueError("only a local recurrence may carry a period outside the support envelope")
    if len(source.source_periods) != 1:
        raise ValueError("a source outside the support envelope names the one period it carries")
    if source.registry_snapshot_refs:
        raise ValueError("a period outside the support envelope has no registry coordinates")


def _validate_reconciliation_target_and_amount(decision: IvaCompensationReconciliationDecision) -> None:
    _validate_reconciliation_target(decision)
    _validate_reconciliation_source_refs(decision)
    _validate_reconciliation_local_amount(decision)
    _validate_reconciliation_selected_amount(decision)


def _validate_reconciliation_target(decision: IvaCompensationReconciliationDecision) -> None:
    if decision.target_period.filing_year != decision.target_year:
        raise ValueError("target_period.filing_year must match target_year")
    target_ref = decision.target_registry_snapshot_ref
    if target_ref.modelo_year != decision.target_year or target_ref.period != decision.target_period.registry_token:
        raise ValueError("target_registry_snapshot_ref must match the Modelo 303 decision target")


def _validate_reconciliation_source_refs(decision: IvaCompensationReconciliationDecision) -> None:
    expected_source_refs = tuple(
        dict.fromkeys(ref for source in decision.authority_sources for ref in source.registry_snapshot_refs)
    )
    if decision.source_registry_snapshot_refs != expected_source_refs:
        raise ValueError("source_registry_snapshot_refs must exactly match the authority-source coordinates")


def _validate_reconciliation_local_amount(decision: IvaCompensationReconciliationDecision) -> None:
    if decision.local_recurrence_amount is None:
        return
    if not any(
        source.source_kind in _REGISTRY_DERIVED_AUTHORITY_SOURCE_KINDS
        and source.amount == decision.local_recurrence_amount
        for source in decision.authority_sources
    ):
        raise ValueError("local_recurrence_amount requires a matching registry-derived authority source")


def _validate_reconciliation_selected_amount(decision: IvaCompensationReconciliationDecision) -> None:
    if decision.selected_authority != "missing" and decision.selected_amount is None:
        raise ValueError("selected_amount is required unless selected_authority is 'missing'")
    if decision.selected_authority == "missing" and decision.selected_amount is not None:
        raise ValueError("selected_amount must be absent when selected_authority is 'missing'")


def _validate_reconciliation_blocked_authority(decision: IvaCompensationReconciliationDecision) -> None:
    if decision.blocked and decision.selected_authority == "aeat_wallet":
        raise ValueError("blocked wallet divergence cannot select aeat_wallet for calculation")


def _validate_reconciliation_operator_explanation(decision: IvaCompensationReconciliationDecision) -> None:
    if decision.reason_identity is IvaCompensationDecisionReason.TAXPAYER_OVERRIDE:
        if decision.operator_explanation is None:
            raise ValueError("taxpayer_override decisions require operator_explanation")
    elif decision.operator_explanation is not None:
        raise ValueError("operator_explanation is allowed only for taxpayer_override decisions")


@runtime_checkable
class IvaCompensationWalletObservationProtocol(Protocol):
    """Structural port for an AEAT IVA-compensation wallet observation.

    Lets the reconciliation decision logic stay in the domain without importing
    the Sede adapter record that produces it; the adapter's
    ``IvaCompensationWalletObservation`` satisfies this protocol structurally.
    Members are read-only (the reconciliation only reads them), which keeps the
    protocol covariant so a record whose attributes are subtypes (e.g. an
    ``AnyHttpUrl`` ``source_url``) still satisfies it.
    """

    @property
    def taxpayer_nif(self) -> str:
        """The NIF the wallet observation was captured for."""
        ...

    @property
    def target_year(self) -> int:
        """The filing year the pending balance is carried into."""
        ...

    @property
    def target_period(self) -> Period:
        """The period the pending balance is carried into."""
        ...

    @property
    def total_pending(self) -> Decimal:
        """The cuota AEAT still shows as pending compensation."""
        ...

    @property
    def source_url(self) -> object:
        """Where on the sede the observation was read from."""
        ...

    @property
    def captured_at(self) -> datetime:
        """When the observation was taken."""
        ...


@runtime_checkable
class LocalIvaCompensationRecurrenceProtocol(Protocol):
    """Structural port for a local Modelo 303 recurrence record.

    The application's ``LocalIvaCompensationRecurrence`` satisfies this protocol
    structurally; the domain projects it into an authority source without
    importing the application layer. Members are read-only for covariance.
    """

    @property
    def amount(self) -> Decimal:
        """The recurrence amount the local record carries."""
        ...

    @property
    def binding_id(self) -> object:
        """The binding this recurrence resolves for."""
        ...

    @property
    def source_kind(self) -> str:
        """Which source family produced the recurrence."""
        ...

    @property
    def source_modelo(self) -> object:
        """The modelo the recurrence was derived from."""
        ...

    @property
    def source_filing_year(self) -> int:
        """The filing year the source belongs to."""
        ...

    @property
    def source_periods(self) -> tuple[Period, ...]:
        """The periods the source covers."""
        ...

    @property
    def source_registry_snapshot_refs(self) -> tuple[RegistrySnapshotRef, ...]:
        """Canonical registry coordinates that produced the recurrence."""
        ...

    @property
    def source_period_outside_support(self) -> bool:
        """Whether the recurrence carries a stated balance for the period just before the support floor."""
        ...

    @property
    def resolved_at(self) -> datetime:
        """When the recurrence was resolved."""
        ...


@dataclass(frozen=True)
class _ReconciliationContext:
    taxpayer_nif: str
    target_year: int
    target_period: Period
    target_registry_snapshot_ref: RegistrySnapshotRef
    wallet_amount: Decimal | None
    local_recurrence_amount: Decimal | None
    override: IvaCompensationOverride | None
    when: UtcInstant
    wallet_captured_at: datetime | None
    stale_wallet: bool
    authority_sources: tuple[IvaCompensationAuthoritySource, ...]


def reconcile_iva_compensation_wallet(
    *,
    taxpayer_nif: str,
    target_year: int,
    target_period: Period,
    target_registry_snapshot_ref: RegistrySnapshotRef,
    wallet: IvaCompensationWalletObservationProtocol | None,
    local_recurrence_amount: Decimal | None,
    local_recurrence_source: IvaCompensationAuthoritySource | None = None,
    override: IvaCompensationOverride | None = None,
    decided_at: datetime | None = None,
    max_wallet_age_days: int = DEFAULT_MAX_WALLET_AGE_DAYS,
    is_first_iva_period: bool = False,
    local_evidence_found_but_unusable: bool = False,
    local_calculation_refusal: IvaCompensationDecisionReason | None = None,
    authority: GovernedFactSource | None = None,
) -> IvaCompensationReconciliationDecision:
    """Return the :class:`IvaCompensationReconciliationDecision` for casilla ``110``.

    ``local_calculation_refusal`` is the caller's answer, from the refund rules
    it resolved, to why a credit of a calculated, unfiled prior period cannot be
    carried; it is one of :data:`LOCAL_CALCULATION_REFUSALS` and only read when
    the recurrence source is such a calculation.

    ``local_evidence_found_but_unusable`` is a caller-asserted fact, in the same
    shape as ``is_first_iva_period``: the caller knows whether it FOUND a prior
    record and failed to interpret it, and this function cannot derive that from
    an absent amount. Without it the no-authority outcome states that nothing is
    available, which is false for that caller and sends an operator looking for
    evidence they already hold.
    """
    if wallet is not None:
        validate_wallet_matches_snapshot(
            wallet,
            taxpayer_nif=taxpayer_nif,
            target_year=target_year,
            target_period=target_period,
        )
    if local_calculation_refusal is not None and local_calculation_refusal not in LOCAL_CALCULATION_REFUSALS:
        raise ValueError(f"{local_calculation_refusal.value!r} is no local-calculation refusal")
    local_recurrence_source = _resolve_local_recurrence_source(
        local_recurrence_amount=local_recurrence_amount,
        local_recurrence_source=local_recurrence_source,
        target_year=target_year,
        target_period=target_period,
        target_registry_snapshot_ref=target_registry_snapshot_ref,
        is_first_iva_period=is_first_iva_period,
    )
    ctx = _build_reconciliation_context(
        taxpayer_nif=taxpayer_nif,
        target_year=target_year,
        target_period=target_period,
        target_registry_snapshot_ref=target_registry_snapshot_ref,
        wallet=wallet,
        local_recurrence_amount=local_recurrence_amount,
        local_recurrence_source=local_recurrence_source,
        override=override,
        decided_at=decided_at,
        max_wallet_age_days=max_wallet_age_days,
    )
    decision = _reconcile_context(
        ctx,
        is_first_iva_period=is_first_iva_period,
        local_recurrence_source=local_recurrence_source,
        local_evidence_found_but_unusable=local_evidence_found_but_unusable,
        local_calculation_refusal=local_calculation_refusal,
    )
    if authority is not None:
        return validate_iva_compensation_reconciliation_decision(decision, authority=authority)
    return decision


def _resolve_local_recurrence_source(
    *,
    local_recurrence_amount: Decimal | None,
    local_recurrence_source: IvaCompensationAuthoritySource | None,
    target_year: int,
    target_period: Period,
    target_registry_snapshot_ref: RegistrySnapshotRef,
    is_first_iva_period: bool,
) -> IvaCompensationAuthoritySource | None:
    if local_recurrence_amount is None or local_recurrence_source is not None:
        return local_recurrence_source
    if not is_first_iva_period:
        raise ValueError("local recurrence values require their canonical registry source coordinate")
    return IvaCompensationAuthoritySource(
        source_kind="local_recurrence",
        amount=local_recurrence_amount,
        source_locator="target-revision:first-iva-period-zero",
        source_modelo="303",
        source_filing_year=target_year,
        source_periods=(target_period,),
        registry_snapshot_refs=(target_registry_snapshot_ref,),
    )


def _build_reconciliation_context(
    *,
    taxpayer_nif: str,
    target_year: int,
    target_period: Period,
    target_registry_snapshot_ref: RegistrySnapshotRef,
    wallet: IvaCompensationWalletObservationProtocol | None,
    local_recurrence_amount: Decimal | None,
    local_recurrence_source: IvaCompensationAuthoritySource | None,
    override: IvaCompensationOverride | None,
    decided_at: datetime | None,
    max_wallet_age_days: int,
) -> _ReconciliationContext:
    when = decided_at if decided_at is not None else now()
    wallet_captured_at = wallet.captured_at if wallet is not None else None
    return _ReconciliationContext(
        taxpayer_nif=taxpayer_nif,
        target_year=target_year,
        target_period=target_period,
        target_registry_snapshot_ref=target_registry_snapshot_ref,
        wallet_amount=wallet.total_pending if wallet is not None else None,
        local_recurrence_amount=local_recurrence_amount,
        override=override,
        when=when,
        wallet_captured_at=wallet_captured_at,
        stale_wallet=is_wallet_stale(wallet_captured_at, when, max_wallet_age_days),
        authority_sources=_authority_sources(
            wallet=wallet,
            local_recurrence_amount=local_recurrence_amount,
            local_recurrence_source=local_recurrence_source,
            override=override,
        ),
    )


def _reconcile_context(
    ctx: _ReconciliationContext,
    *,
    is_first_iva_period: bool,
    local_recurrence_source: IvaCompensationAuthoritySource | None,
    local_evidence_found_but_unusable: bool,
    local_calculation_refusal: IvaCompensationDecisionReason | None,
) -> IvaCompensationReconciliationDecision:
    if ctx.override is not None:
        return _override_reconciliation_decision(ctx)

    if is_first_iva_period:
        first_period_decision = _first_period_zero_decision(ctx)
        if first_period_decision is not None:
            return first_period_decision

    if ctx.wallet_amount is None and _is_local_calculation_source(local_recurrence_source):
        return _local_calculation_decision(ctx, refusal=local_calculation_refusal)

    if ctx.wallet_amount is None:
        return _missing_wallet_decision(
            ctx,
            local_recurrence_source=local_recurrence_source,
            local_evidence_found_but_unusable=local_evidence_found_but_unusable,
        )

    if ctx.stale_wallet:
        return _stale_wallet_decision(ctx)

    return _fresh_wallet_decision(ctx)


def _decision(
    ctx: _ReconciliationContext,
    *,
    selected_authority: IvaCompensationAuthority,
    selected_amount: Decimal | None,
    wallet_amount: Decimal | None,
    local_recurrence_amount: Decimal | None,
    override_amount: Decimal | None,
    divergence: IvaCompensationDivergence,
    blocked: bool,
    stale_wallet: bool,
    reason_identity: IvaCompensationDecisionReason,
    operator_explanation: str | None = None,
    wallet_captured_at: datetime | None,
    local_evidence_found_but_unusable: bool = False,
) -> IvaCompensationReconciliationDecision:
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=ctx.taxpayer_nif,
        target_year=ctx.target_year,
        target_period=ctx.target_period,
        target_registry_snapshot_ref=ctx.target_registry_snapshot_ref,
        source_registry_snapshot_refs=tuple(
            dict.fromkeys(ref for source in ctx.authority_sources for ref in source.registry_snapshot_refs)
        ),
        selected_authority=selected_authority,
        selected_amount=selected_amount,
        wallet_amount=wallet_amount,
        local_recurrence_amount=local_recurrence_amount,
        override_amount=override_amount,
        divergence=divergence,
        blocked=blocked,
        stale_wallet=stale_wallet,
        reason_identity=reason_identity,
        operator_explanation=operator_explanation,
        local_evidence_found_but_unusable=local_evidence_found_but_unusable,
        wallet_captured_at=wallet_captured_at,
        authority_sources=ctx.authority_sources,
        decided_at=ctx.when,
    )


def _override_reconciliation_decision(ctx: _ReconciliationContext) -> IvaCompensationReconciliationDecision:
    override = ctx.override
    if override is None:
        raise ValueError("an override reconciliation decision requires the taxpayer override it selects")
    return _decision(
        ctx,
        selected_authority="taxpayer_override",
        selected_amount=override.amount,
        wallet_amount=ctx.wallet_amount,
        local_recurrence_amount=ctx.local_recurrence_amount,
        override_amount=override.amount,
        divergence="override",
        blocked=False,
        stale_wallet=ctx.stale_wallet,
        reason_identity=IvaCompensationDecisionReason.TAXPAYER_OVERRIDE,
        operator_explanation=override.operator_explanation,
        wallet_captured_at=ctx.wallet_captured_at,
    )


def _first_period_zero_decision(ctx: _ReconciliationContext) -> IvaCompensationReconciliationDecision | None:
    effective_zero = Decimal("0")
    if ctx.wallet_amount is not None and ctx.wallet_amount == effective_zero and not ctx.stale_wallet:
        return _decision(
            ctx,
            selected_authority="aeat_wallet",
            selected_amount=effective_zero,
            wallet_amount=effective_zero,
            local_recurrence_amount=ctx.local_recurrence_amount,
            override_amount=None,
            divergence="first_period_zero",
            blocked=False,
            stale_wallet=False,
            reason_identity=IvaCompensationDecisionReason.FIRST_PERIOD_ZERO_AEAT_WALLET,
            wallet_captured_at=ctx.wallet_captured_at,
        )
    local_recurrence_is_zero = ctx.local_recurrence_amount is not None and ctx.local_recurrence_amount == effective_zero
    if ctx.wallet_amount is None and local_recurrence_is_zero:
        return _decision(
            ctx,
            selected_authority="local_recurrence",
            selected_amount=effective_zero,
            wallet_amount=None,
            local_recurrence_amount=effective_zero,
            override_amount=None,
            divergence="first_period_zero",
            blocked=False,
            stale_wallet=False,
            reason_identity=IvaCompensationDecisionReason.FIRST_PERIOD_ZERO_LOCAL_RECURRENCE,
            wallet_captured_at=None,
        )
    return None


def _missing_wallet_decision(
    ctx: _ReconciliationContext,
    *,
    local_recurrence_source: IvaCompensationAuthoritySource | None,
    local_evidence_found_but_unusable: bool = False,
) -> IvaCompensationReconciliationDecision:
    if ctx.local_recurrence_amount is None:
        return _decision(
            ctx,
            selected_authority="missing",
            selected_amount=None,
            wallet_amount=None,
            local_recurrence_amount=None,
            override_amount=None,
            divergence="missing",
            blocked=True,
            stale_wallet=False,
            reason_identity=(
                IvaCompensationDecisionReason.LOCAL_EVIDENCE_UNREADABLE
                if local_evidence_found_but_unusable
                else IvaCompensationDecisionReason.NO_USABLE_AUTHORITY
            ),
            local_evidence_found_but_unusable=local_evidence_found_but_unusable,
            wallet_captured_at=None,
        )
    if _is_filed_history_source(local_recurrence_source):
        if ctx.local_recurrence_amount == Decimal("0"):
            return _decision(
                ctx,
                selected_authority="filed_history",
                selected_amount=Decimal("0"),
                wallet_amount=None,
                local_recurrence_amount=Decimal("0"),
                override_amount=None,
                divergence="filed_history_zero",
                blocked=False,
                stale_wallet=False,
                reason_identity=IvaCompensationDecisionReason.FILED_HISTORY_ZERO,
                wallet_captured_at=None,
            )
        return _decision(
            ctx,
            selected_authority="filed_history",
            selected_amount=ctx.local_recurrence_amount,
            wallet_amount=None,
            local_recurrence_amount=ctx.local_recurrence_amount,
            override_amount=None,
            divergence="filed_history_only",
            blocked=True,
            stale_wallet=False,
            reason_identity=IvaCompensationDecisionReason.FILED_HISTORY_REQUIRES_OVERRIDE,
            wallet_captured_at=None,
        )
    if ctx.local_recurrence_amount == Decimal("0"):
        return _decision(
            ctx,
            selected_authority="local_recurrence",
            selected_amount=Decimal("0"),
            wallet_amount=None,
            local_recurrence_amount=Decimal("0"),
            override_amount=None,
            divergence="local_recurrence_zero",
            blocked=False,
            stale_wallet=False,
            reason_identity=IvaCompensationDecisionReason.LOCAL_RECURRENCE_ZERO,
            wallet_captured_at=None,
        )
    return _decision(
        ctx,
        selected_authority="local_recurrence",
        selected_amount=ctx.local_recurrence_amount,
        wallet_amount=None,
        local_recurrence_amount=ctx.local_recurrence_amount,
        override_amount=None,
        divergence="wallet_missing",
        blocked=True,
        stale_wallet=False,
        reason_identity=IvaCompensationDecisionReason.LOCAL_RECURRENCE_REQUIRES_OVERRIDE,
        wallet_captured_at=None,
    )


def _local_calculation_decision(
    ctx: _ReconciliationContext,
    *,
    refusal: IvaCompensationDecisionReason | None,
) -> IvaCompensationReconciliationDecision:
    """Carry a calculated, unfiled prior period's credit at calculation grade, or refuse it with ``refusal``.

    The amount is the taxpayer's own calculation, neither AEAT's wallet nor a
    filed declaration, so verification, filing and export refuse it until one
    of those exists; ``local_calculation_only`` names that state.
    """
    amount = ctx.local_recurrence_amount
    if amount is None:
        raise ValueError("a local-calculation decision requires the amount the prior calculation carries")
    return _decision(
        ctx,
        selected_authority="local_calculation",
        selected_amount=amount,
        wallet_amount=None,
        local_recurrence_amount=amount,
        override_amount=None,
        divergence="local_calculation_only",
        blocked=refusal is not None,
        stale_wallet=False,
        reason_identity=refusal or IvaCompensationDecisionReason.LOCAL_CALCULATION_CALCULATION_GRADE,
        wallet_captured_at=None,
    )


def _stale_wallet_decision(ctx: _ReconciliationContext) -> IvaCompensationReconciliationDecision:
    if ctx.wallet_amount is None:
        raise ValueError("a stale-wallet decision requires the wallet amount whose capture went stale")
    if ctx.local_recurrence_amount is None:
        return _decision(
            ctx,
            selected_authority="missing",
            selected_amount=None,
            wallet_amount=ctx.wallet_amount,
            local_recurrence_amount=None,
            override_amount=None,
            divergence="wallet_stale",
            blocked=True,
            stale_wallet=True,
            reason_identity=IvaCompensationDecisionReason.STALE_WALLET_NO_LOCAL_RECURRENCE,
            wallet_captured_at=ctx.wallet_captured_at,
        )
    return _decision(
        ctx,
        selected_authority="local_recurrence",
        selected_amount=ctx.local_recurrence_amount,
        wallet_amount=ctx.wallet_amount,
        local_recurrence_amount=ctx.local_recurrence_amount,
        override_amount=None,
        divergence="wallet_stale",
        blocked=True,
        stale_wallet=True,
        reason_identity=IvaCompensationDecisionReason.STALE_WALLET_LOCAL_RECURRENCE_REQUIRES_OVERRIDE,
        wallet_captured_at=ctx.wallet_captured_at,
    )


def _fresh_wallet_decision(ctx: _ReconciliationContext) -> IvaCompensationReconciliationDecision:
    if ctx.wallet_amount is None:
        raise ValueError("a fresh-wallet decision requires the wallet amount it reconciles against")
    if ctx.local_recurrence_amount is not None and ctx.wallet_amount != ctx.local_recurrence_amount:
        divergence: IvaCompensationDivergence = (
            "wallet_higher" if ctx.wallet_amount > ctx.local_recurrence_amount else "wallet_lower"
        )
        return _decision(
            ctx,
            selected_authority="missing",
            selected_amount=None,
            wallet_amount=ctx.wallet_amount,
            local_recurrence_amount=ctx.local_recurrence_amount,
            override_amount=None,
            divergence=divergence,
            blocked=True,
            stale_wallet=False,
            reason_identity=IvaCompensationDecisionReason.WALLET_LOCAL_RECURRENCE_DIVERGENCE,
            wallet_captured_at=ctx.wallet_captured_at,
        )
    reason = IvaCompensationDecisionReason.AEAT_WALLET_VALIDATED
    if ctx.local_recurrence_amount is None:
        reason = IvaCompensationDecisionReason.AEAT_WALLET_UNCROSSCHECKED
    return _decision(
        ctx,
        selected_authority="aeat_wallet",
        selected_amount=ctx.wallet_amount,
        wallet_amount=ctx.wallet_amount,
        local_recurrence_amount=ctx.local_recurrence_amount,
        override_amount=None,
        divergence="wallet_only" if ctx.local_recurrence_amount is None else "match",
        blocked=False,
        stale_wallet=False,
        reason_identity=reason,
        wallet_captured_at=ctx.wallet_captured_at,
    )


def _authority_sources(
    *,
    wallet: IvaCompensationWalletObservationProtocol | None,
    local_recurrence_amount: Decimal | None,
    local_recurrence_source: IvaCompensationAuthoritySource | None,
    override: IvaCompensationOverride | None,
) -> tuple[IvaCompensationAuthoritySource, ...]:
    sources: list[IvaCompensationAuthoritySource] = []
    if wallet is not None:
        sources.append(
            IvaCompensationAuthoritySource(
                source_kind="aeat_wallet",
                amount=wallet.total_pending,
                source_locator=str(wallet.source_url),
                captured_at=wallet.captured_at,
                registry_snapshot_refs=(),
            ),
        )
    if local_recurrence_amount is not None:
        if local_recurrence_source is None:
            raise ValueError("local recurrence source coordinate was not supplied")
        recurrence_source = local_recurrence_source
        if recurrence_source.source_kind == _FILED_HISTORY_OBSERVATION:
            sources.append(
                IvaCompensationAuthoritySource(
                    source_kind="local_recurrence",
                    amount=local_recurrence_amount,
                    source_locator="local-recurrence:modelo-303-compensacion-pendiente-anteriores",
                    captured_at=recurrence_source.captured_at,
                    source_modelo=recurrence_source.source_modelo,
                    source_filing_year=recurrence_source.source_filing_year,
                    source_periods=recurrence_source.source_periods,
                    registry_snapshot_refs=recurrence_source.registry_snapshot_refs,
                ),
            )
        sources.append(recurrence_source)
    if override is not None:
        sources.append(
            IvaCompensationAuthoritySource(
                source_kind="taxpayer_override",
                amount=override.amount,
                source_locator=override.evidence_locator,
                captured_at=override.recorded_at,
                registry_snapshot_refs=(),
            ),
        )
    return tuple(sources)


def _is_filed_history_source(source: IvaCompensationAuthoritySource | None) -> bool:
    return source is not None and source.source_kind == _FILED_HISTORY_OBSERVATION


def _is_local_calculation_source(source: IvaCompensationAuthoritySource | None) -> bool:
    return source is not None and source.source_kind == LOCAL_CALCULATION_SOURCE_KIND


def local_recurrence_authority_source(
    recurrence: LocalIvaCompensationRecurrenceProtocol | None,
) -> IvaCompensationAuthoritySource | None:
    """Project a local Modelo 303 recurrence record into an :class:`IvaCompensationAuthoritySource`."""
    if recurrence is None:
        return None
    amount = Decimal(recurrence.amount)
    binding_id = str(recurrence.binding_id)
    source_modelo = str(recurrence.source_modelo)
    source_filing_year = recurrence.source_filing_year
    source_periods = tuple(recurrence.source_periods)
    resolved_at = recurrence.resolved_at
    source_locator = str(
        getattr(recurrence, "source_locator", None) or f"binding:{binding_id}",
    )
    source_kind: IvaCompensationAuthorityKind = (
        _FILED_HISTORY_OBSERVATION
        if recurrence.source_kind in _AEAT_FILED_HISTORY_SOURCE_KINDS
        else LOCAL_CALCULATION_SOURCE_KIND
        if recurrence.source_kind == LOCAL_CALCULATION_SOURCE_KIND
        else "local_recurrence"
    )
    return IvaCompensationAuthoritySource(
        source_kind=source_kind,
        amount=amount,
        source_locator=source_locator,
        captured_at=resolved_at,
        source_modelo=source_modelo,
        source_filing_year=source_filing_year,
        source_periods=source_periods,
        registry_snapshot_refs=recurrence.source_registry_snapshot_refs,
        source_period_outside_support=recurrence.source_period_outside_support,
    )


def validate_wallet_matches_snapshot(
    wallet: IvaCompensationWalletObservationProtocol,
    *,
    taxpayer_nif: str,
    target_year: int,
    target_period: Period,
) -> None:
    """Refuse a wallet observation that does not match the requested Modelo 303 target."""
    if wallet.taxpayer_nif != taxpayer_nif:
        raise IvaCompensationReconciliationInputError(
            translated_message="errors.refused.reconciliation_evidence_invalid",
            context={"taxpayer_matches_request": False},
        )
    if wallet.target_year != target_year or wallet.target_period != target_period:
        raise IvaCompensationReconciliationInputError(
            translated_message="errors.refused.reconciliation_evidence_invalid",
            context={
                "wallet_target_year": str(wallet.target_year),
                "wallet_target_period": str(wallet.target_period),
                "snapshot_target_year": str(target_year),
                "snapshot_target_period": str(target_period),
            },
        )


def is_wallet_stale(
    captured_at: datetime | None,
    decided_at: datetime,
    max_wallet_age_days: int,
) -> bool:
    """Apply the wallet capture age limit consistently during capture and replay.

    The age is counted in Madrid business days, the date a served form is keyed
    by, so every instant of one Spanish day gives the same answer.
    """
    if captured_at is None:
        return False
    if max_wallet_age_days < 0:
        raise IvaWalletReconciliationError(
            translated_message="errors.refused.refused_iva_wallet_reconciliation_invariant",
            context={"max_wallet_age_days": str(max_wallet_age_days), "non_negative": False},
        )
    age = _madrid_business_date(decided_at) - _madrid_business_date(captured_at)
    return age.days > max_wallet_age_days


def _madrid_business_date(instant: datetime) -> date:
    """The Spanish civil date of an aware instant; a naive one names no instant and is refused."""
    if instant.tzinfo is None:
        raise CoreValidationError("datetime must be timezone-aware")
    return instant.astimezone(MADRID_TZ).date()


__all__ = [
    "DEFAULT_MAX_WALLET_AGE_DAYS",
    "LOCAL_CALCULATION_REFUSALS",
    "LOCAL_CALCULATION_SOURCE_KIND",
    "IvaCompensationAuthority",
    "IvaCompensationAuthorityKind",
    "IvaCompensationAuthoritySource",
    "IvaCompensationDivergence",
    "IvaCompensationOverride",
    "IvaCompensationReconciliationDecision",
    "IvaCompensationWalletObservationProtocol",
    "LocalIvaCompensationRecurrenceProtocol",
    "create_iva_compensation_reconciliation_decision",
    "is_wallet_stale",
    "load_iva_compensation_reconciliation_decision",
    "load_iva_compensation_reconciliation_decision_json",
    "local_recurrence_authority_source",
    "reconcile_iva_compensation_wallet",
    "validate_iva_compensation_reconciliation_decision",
    "validate_wallet_matches_snapshot",
]
