"""Regulatory IVA-compensation carry-forward logic for Modelo 303.

This module owns the typed period-state and carry-forward-lot records, the
FIFO projection that turns filed-period states into source-period lots, and
the year-level carry-window review policy. The report requires the caller's
held authority operation to resolve the governed window for each source period;
it never opens or discovers authority itself. Repositories, port adapters, and
orchestration that wire these pieces to persistence live in the application
layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import BaseModel, Field, NonNegativeInt, StringConstraints, model_validator

from ...core.decimal.constants import ZERO
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FOUR_DIGIT_YEAR_FIRST, FOUR_DIGIT_YEAR_LAST, FilingYear
from ...core.identity.aeat_expediente import AeatExpedienteId
from ...core.identity.digest import ContentDigest
from ...core.identity.documents import IdentityError
from ...core.identity.tax_id import validate_spanish_tax_id
from ...core.iva_compensation_provenance import IvaCompensationStateProvenance
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period, PeriodKind, StandardPeriodCode
from ...core.time.utc import UtcInstant
from ..calculations.registry.authority import PinnedAuthorityOperation
from ..calculations.registry.form_codes import form_for_role
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.schema_references import RegistrySnapshotRef
from ..calculations.registry.tax_id_format import runtime_tax_id_format

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource
from .carry_window import resolve_iva_compensation_carry_window_years
from .errors import (
    IvaCompensationCarryForwardPolicyError,
    IvaCompensationYearRangeError,
)

_ANNUAL_SORT_RANK = 99
_OTHER_PERIOD_SORT_RANK = 100
"""Both sort after every month and quarter."""

#: The provenances whose rows declare an opening carry-forward balance rather
#: than generating credit in a filed period. Both members belong here: the
#: retired ``status`` literal wrote one token for a seed AND a correction, so
#: branching on it silently treated the two as one path.
OPERATOR_DECLARED_PROVENANCES = frozenset(
    {
        IvaCompensationStateProvenance.OPERATOR_SEED,
        IvaCompensationStateProvenance.OPERATOR_CORRECTION,
    },
)


class IvaCompensationExpiryReviewState(StrEnum):
    """Review state for an IVA compensation carry-forward lot."""

    ACTIVE = "active"
    EXPIRY_REVIEW_DUE = "expiry_review_due"
    EXPIRED_REVIEW_REQUIRED = "expired_review_required"


_StructuralTaxId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


def _normalize_subject_tax_id(value: str | None, *, authority: GovernedFactSource) -> str | None:
    if value is None:
        return None
    try:
        return validate_spanish_tax_id(value, runtime_tax_id_format(authority=authority))
    except IdentityError as exc:
        raise ValueError(str(exc)) from exc


class IvaCompensationPeriodState(BaseModel):
    """Latest known Modelo 303 compensation state for one filed period."""

    model_config = STRICT_FROZEN_CONFIG

    taxpayer_nif: _StructuralTaxId | None = Field(
        default=None,
        description=(
            "The filing subject, validated through the canonical Spanish "
            "tax-identifier authority at governed boundaries. None is the declared 'subject not "
            "carried' case: the annual-partition reconstruction rebuilds "
            "period states from casilla observations, which record no "
            "taxpayer, and those states are computational scaffold that is "
            "never persisted. Every state that IS persisted or surfaced to an "
            "operator carries a real identifier, and a malformed one is "
            "refused here rather than reaching carry-forward, wallet-balance "
            "or live-history consumers as if it identified the subject."
        ),
    )
    filing_year: FilingYear
    period: Period
    registry_snapshot_ref: RegistrySnapshotRef | None = Field(
        description=(
            "The registry design of the period. None only on an opening balance "
            "the person stated for a period the support envelope does not admit: "
            "no edition is selected for it and nothing of that period is "
            "calculated, so only its carried figure exists, as the person's own "
            "statement."
        ),
    )
    provenance: IvaCompensationStateProvenance = Field(
        description=(
            "Which of the five supplying paths built this row. Required with no "
            "default, so a new supplying path must declare its own provenance "
            "rather than inherit one it never chose. Constrained against "
            "expediente_id and status by the validator below."
        ),
    )
    expediente_id: AeatExpedienteId | None = Field(
        default=None,
        description=(
            "The AEAT-issued expediente: present on an AEAT capture, None on "
            "every other path. The four non-AEAT paths each used to mint a "
            "synthetic marker into this field (manual-seed, manual-correction, "
            "local-<ref>, obs-<year>-<period>), which made an operator-supplied "
            "string structurally indistinguishable from an identifier AEAT "
            "issued. Nothing is lost by dropping them: each was a lossier "
            "duplicate of the source_observation_key written at the same site."
        ),
    )
    status: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description=(
            "The AEAT-PRINTED register status, and nothing else. None on every "
            "non-AEAT path. This field once carried three incompatible subjects "
            "at once -- an AEAT register status, an observation source-kind "
            "token, and two app lifecycle literals -- so provenance was readable "
            "off two fields that could disagree, and an operator seed was "
            "indistinguishable from an operator correction because both wrote "
            "the same literal. Provenance now has its own typed field."
        ),
    )
    presented_at: UtcInstant
    prior_pending_amount: Decimal | None = None
    applied_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    pending_for_later_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    period_result_amount: Decimal | None = None
    final_result_amount: Decimal | None = None
    generated_amount: Decimal = Field(ge=Decimal("0"))
    available_end_amount: Decimal = Field(ge=Decimal("0"))
    source_observation_key: str = Field(min_length=1, max_length=128)
    source_artefact_sha256: ContentDigest | None = Field(
        default=None,
        description=(
            "SHA-256 of the filed artefact this state was read from, typed "
            "through the canonical content-digest authority. None is the "
            "declared 'no artefact captured' case -- a registry-observation "
            "or manually seeded state carries no submitted file. A value that "
            "IS present identifies content-addressed evidence, so it must "
            "carry the canonical lowercase hex-64 shape: a 64-character "
            "non-digest would otherwise be persisted alongside valid "
            "compensation history and later be resolved as if it addressed "
            "the artefact."
        ),
    )

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _expediente_and_status_match_provenance(self) -> IvaCompensationPeriodState:
        is_aeat = self.provenance is IvaCompensationStateProvenance.AEAT_CAPTURE
        if is_aeat and self.expediente_id is None:
            raise ValueError(
                "an aeat_capture compensation state must carry the AEAT-issued expediente_id",
            )
        if not is_aeat and self.expediente_id is not None:
            raise ValueError(
                f"a {self.provenance.value} compensation state must not carry an "
                "expediente_id: only an AEAT capture receives one from AEAT",
            )
        if not is_aeat and self.status is not None:
            raise ValueError(
                f"a {self.provenance.value} compensation state must not carry a "
                "status: that field reports the AEAT-printed register status only",
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _period_year_matches(self) -> IvaCompensationPeriodState:
        if self.period.filing_year != self.filing_year:
            raise ValueError("period.filing_year must match filing_year")
        reference = self.registry_snapshot_ref
        if reference is None:
            if self.provenance not in OPERATOR_DECLARED_PROVENANCES:
                raise ValueError("only an opening balance the person stated may carry no registry design")
            return self
        if reference.modelo_year != self.filing_year or reference.period != self.period.registry_token:
            raise ValueError("registry_snapshot_ref must match the Modelo 303 period state coordinate")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate subject identity and period form role against ``authority``."""
        selected = require_explicit_authority(authority, subject="IVA compensation period state")
        normalized_nif = _normalize_subject_tax_id(self.taxpayer_nif, authority=selected)
        reference = self.registry_snapshot_ref
        if reference is not None and reference.modelo != form_for_role("iva.periodic", authority=selected):
            raise ValueError("registry_snapshot_ref must match the Modelo 303 period state coordinate")
        if normalized_nif != self.taxpayer_nif:
            return self.model_copy(update={"taxpayer_nif": normalized_nif})
        return self


class IvaCompensationCarryForwardLot(BaseModel):
    """One generated IVA compensation balance tracked from its source period."""

    model_config = STRICT_FROZEN_CONFIG

    taxpayer_nif: _StructuralTaxId | None = Field(
        default=None,
        description=(
            "The filing subject carried through from the source period state; "
            "None where that state declared no subject (see "
            ":class:`IvaCompensationPeriodState`)."
        ),
    )
    source_filing_year: FilingYear
    source_period: Period
    generated_amount: Decimal = Field(ge=ZERO)
    applied_amount: Decimal = Field(ge=ZERO)
    remaining_amount: Decimal = Field(ge=ZERO)
    age_years: NonNegativeInt
    expiry_review_state: IvaCompensationExpiryReviewState
    source_observation_key: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _amounts_balance(self) -> IvaCompensationCarryForwardLot:
        if self.source_period.filing_year != self.source_filing_year:
            raise ValueError("source_period.filing_year must match source_filing_year")
        if self.applied_amount + self.remaining_amount != self.generated_amount:
            raise ValueError("applied_amount + remaining_amount must equal generated_amount")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate subject identity against ``authority``."""
        selected = require_explicit_authority(authority, subject="IVA compensation carry-forward lot")
        normalized_nif = _normalize_subject_tax_id(self.taxpayer_nif, authority=selected)
        if normalized_nif != self.taxpayer_nif:
            return self.model_copy(update={"taxpayer_nif": normalized_nif})
        return self


def validate_iva_compensation_period_state(
    state: IvaCompensationPeriodState,
    *,
    authority: GovernedFactSource,
) -> IvaCompensationPeriodState:
    """Validate an :class:`IvaCompensationPeriodState` against ``authority``."""
    return validate_governed_model(state, authority=authority)


def create_iva_compensation_period_state(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> IvaCompensationPeriodState:
    """Construct and govern-validate an :class:`IvaCompensationPeriodState`."""
    return load_governed_model(IvaCompensationPeriodState, fields, authority=authority)


def load_iva_compensation_period_state(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> IvaCompensationPeriodState:
    """Decode and govern-validate an :class:`IvaCompensationPeriodState` from raw data."""
    return load_governed_model(IvaCompensationPeriodState, data, authority=authority, strict=strict)


def load_iva_compensation_period_state_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> IvaCompensationPeriodState:
    """Decode and govern-validate an :class:`IvaCompensationPeriodState` from JSON."""
    return load_governed_model_json(IvaCompensationPeriodState, payload, authority=authority, strict=strict)


def validate_iva_compensation_carry_forward_lot(
    lot: IvaCompensationCarryForwardLot,
    *,
    authority: GovernedFactSource,
) -> IvaCompensationCarryForwardLot:
    """Validate an :class:`IvaCompensationCarryForwardLot` against ``authority``."""
    return validate_governed_model(lot, authority=authority)


def create_iva_compensation_carry_forward_lot(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> IvaCompensationCarryForwardLot:
    """Construct and govern-validate an :class:`IvaCompensationCarryForwardLot`."""
    return load_governed_model(IvaCompensationCarryForwardLot, fields, authority=authority)


def load_iva_compensation_carry_forward_lot(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> IvaCompensationCarryForwardLot:
    """Decode and govern-validate an :class:`IvaCompensationCarryForwardLot` from raw data."""
    return load_governed_model(IvaCompensationCarryForwardLot, data, authority=authority, strict=strict)


def load_iva_compensation_carry_forward_lot_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> IvaCompensationCarryForwardLot:
    """Decode and govern-validate an :class:`IvaCompensationCarryForwardLot` from JSON."""
    return load_governed_model_json(IvaCompensationCarryForwardLot, payload, authority=authority, strict=strict)


class IvaCompensationCarryForwardReport(BaseModel):
    """Carry-forward lot projection from filed Modelo 303 compensation history."""

    model_config = STRICT_FROZEN_CONFIG

    as_of_year: FilingYear
    lots: tuple[IvaCompensationCarryForwardLot, ...]
    unallocated_applied_amount: Decimal = Field(ge=ZERO)
    opening_applied_amount: Decimal = Field(default=ZERO, ge=ZERO)
    """How much of the opening balance handed to the builder the states applied.

    The opening balance is credit generated before the first state, so FIFO
    consumes it before any lot the states generate. Zero when no opening balance
    was declared, which leaves every other figure exactly as without one.
    """


@dataclass(slots=True)
class _WorkingCarryForwardLot:
    """Mutable accumulator for one generated lot during FIFO allocation."""

    taxpayer_nif: str | None
    source_filing_year: int
    source_period: Period
    generated_amount: Decimal
    applied_amount: Decimal
    remaining_amount: Decimal
    source_observation_key: str


def derive_303_compensation_available(
    *,
    posterior: Decimal,
    resultado: Decimal,
    refunded: bool = False,
) -> Decimal:
    """Modelo 303 end-of-period available compensation carry-forward.

    ``available`` equals ``iva.compensacion-pendiente-periodos-posteriores``
    (AEAT box 87) plus generated, where generated is
    ``max(0, -iva.resultado)`` (AEAT box 69). A negative result (a quota a
    compensar) generates new carry-forward; a positive result generates none.

    When ``refunded`` is ``True`` the period's negative result is requested as
    devolución (fichero "Tipo de declaración" ``D``) rather than carried forward:
    the generated credit is excluded from compensación carry, so the GENERATED
    component is zero and ``available = posterior`` only (for a full monthly/annual
    devolución request the posterior is also zero, so the period carries nothing).
    The default ``False`` keeps the standard compensación (``C``) behaviour, where
    the negative result generates the carry. Legal basis: RD 1624/1992 art. 30 /
    Ley 37/1992 art. 116 — a devolución-requested credit is not carried.
    """
    generated = ZERO if refunded else max(ZERO, -resultado)
    return posterior + generated


def build_iva_compensation_carry_forward_report(
    states: tuple[IvaCompensationPeriodState, ...],
    *,
    as_of_year: int,
    operation: PinnedAuthorityOperation,
    opening_balance: Decimal | None = None,
) -> IvaCompensationCarryForwardReport:
    """Project filed-period compensation states into source-period lots.

    Applications of prior compensation are allocated FIFO across earlier
    generated lots. Current-period generation is added after any
    application recorded for that same period, matching Modelo 303's
    prior-balance-before-new-generation shape.

    ``opening_balance`` is credit already pending before the first state, such
    as the earlier ejercicios' credit a single year's states open with. Being
    the oldest credit it is consumed first, and the amount consumed is reported
    as ``opening_applied_amount``. Without it, an application in a year that
    also generated credit would be charged to that year's lot and the older
    credit would look unapplied. A negative balance is refused by the report's
    own non-negative ``opening_applied_amount``.

    The returned ACTIVE, EXPIRY_REVIEW_DUE, and EXPIRED_REVIEW_REQUIRED states
    are coarse review indicators based on as_of_year. They do not calculate a
    filing-date statutory deadline. The governed carry-window fact is resolved
    for each lot using that lot's period end and the same held operation
    supplied by the caller. A source period without a calendar span is refused
    rather than assigned an invented date.

    Returns an :class:`IvaCompensationCarryForwardReport`.
    """
    _validate_carry_forward_as_of_year(as_of_year)
    ordered = tuple(sorted(states, key=lambda item: (item.filing_year, iva_compensation_period_sort_key(item.period))))
    working: list[_WorkingCarryForwardLot] = []
    unallocated_applied = ZERO
    opening_remaining = opening_balance if opening_balance is not None else ZERO
    opening_applied = ZERO
    for state in ordered:
        applied = state.applied_amount or ZERO
        from_opening = min(opening_remaining, applied)
        opening_remaining -= from_opening
        opening_applied += from_opening
        unallocated_applied += _allocate_state_application(applied - from_opening, working)
        _append_state_carry_forward_lot(state, working)
    lots = _materialize_carry_forward_lots(working, as_of_year=as_of_year, operation=operation)
    return IvaCompensationCarryForwardReport(
        as_of_year=as_of_year,
        lots=lots,
        unallocated_applied_amount=unallocated_applied,
        opening_applied_amount=opening_applied,
    )


def iva_compensation_year_opening_balance(
    period_states: tuple[IvaCompensationPeriodState, ...],
    *,
    filing_year: int,
) -> Decimal | None:
    """Return the credit pending from earlier ejercicios when ``filing_year`` opened.

    Modelo 303 box [110] of the ejercicio's first autoliquidación holds only
    credit generated in earlier ejercicios, and box [87] is [110] - [78], so the
    opening balance is that state's pending-for-later amount plus its applied
    amount when the prior pending amount itself was not captured.

    ``None`` when the year's first filed state is not its first period, or when
    that state carries neither a non-negative prior pending amount nor box
    [87]: the opening balance is then unknown, which is not the same as zero.
    """
    year_states = sorted(
        (state for state in period_states if state.filing_year == filing_year),
        key=lambda state: iva_compensation_period_sort_key(state.period),
    )
    if not year_states:
        return None
    first = year_states[0]
    if iva_compensation_period_sort_key(first.period)[0] != 1:
        return None
    if first.prior_pending_amount is not None:
        return first.prior_pending_amount if first.prior_pending_amount >= ZERO else None
    if first.pending_for_later_amount is None:
        return None
    return first.pending_for_later_amount + (first.applied_amount or ZERO)


def _validate_carry_forward_as_of_year(as_of_year: int) -> None:
    if not FOUR_DIGIT_YEAR_FIRST <= as_of_year <= FOUR_DIGIT_YEAR_LAST:
        raise IvaCompensationYearRangeError(
            translated_message="errors.refused.refused_iva_compensation_year_range",
            context={"as_of_year": as_of_year, "min_year": FOUR_DIGIT_YEAR_FIRST, "max_year": FOUR_DIGIT_YEAR_LAST},
        )


def _allocate_state_application(
    applied_amount: Decimal,
    working: list[_WorkingCarryForwardLot],
) -> Decimal:
    remaining_to_allocate = applied_amount
    for lot in working:
        if remaining_to_allocate <= ZERO:
            break
        consumed = min(lot.remaining_amount, remaining_to_allocate)
        lot.applied_amount = lot.applied_amount + consumed
        lot.remaining_amount = lot.remaining_amount - consumed
        remaining_to_allocate -= consumed
    return remaining_to_allocate


def _append_state_carry_forward_lot(
    state: IvaCompensationPeriodState,
    working: list[_WorkingCarryForwardLot],
) -> None:
    # A filed period contributes a lot equal to the credit it GENERATED this
    # period. An operator-declared opening balance generated nothing in a
    # filed period (generated_amount == 0) but declares a prior carry-forward
    # in available_end_amount; surface that balance as a lot too, so
    # `iva-wallet balance` reflects it (lot_count > 0) instead of reporting an
    # empty wallet. The two cases are mutually exclusive (an operator-declared
    # opening balance never carries generated_amount), so no double-counting.
    lot_amount = _state_carry_forward_amount(state)
    if lot_amount <= ZERO:
        return
    working.append(
        _WorkingCarryForwardLot(
            taxpayer_nif=state.taxpayer_nif,
            source_filing_year=state.filing_year,
            source_period=state.period,
            generated_amount=lot_amount,
            applied_amount=ZERO,
            remaining_amount=lot_amount,
            source_observation_key=state.source_observation_key,
        ),
    )


def _state_carry_forward_amount(state: IvaCompensationPeriodState) -> Decimal:
    if state.generated_amount > ZERO:
        return state.generated_amount
    if state.provenance in OPERATOR_DECLARED_PROVENANCES:
        return state.available_end_amount
    return ZERO


def _materialize_carry_forward_lots(
    working: list[_WorkingCarryForwardLot],
    *,
    as_of_year: int,
    operation: PinnedAuthorityOperation,
) -> tuple[IvaCompensationCarryForwardLot, ...]:
    return tuple(
        create_iva_compensation_carry_forward_lot(
            authority=operation,
            taxpayer_nif=item.taxpayer_nif,
            source_filing_year=item.source_filing_year,
            source_period=item.source_period,
            generated_amount=item.generated_amount,
            applied_amount=item.applied_amount,
            remaining_amount=item.remaining_amount,
            age_years=max(0, as_of_year - item.source_filing_year),
            expiry_review_state=expiry_review_state(
                source_filing_year=item.source_filing_year,
                source_period=item.source_period,
                as_of_year=as_of_year,
                operation=operation,
            ),
            source_observation_key=item.source_observation_key,
        )
        for item in working
    )


class IvaCompensationYearEndCarryPartition(BaseModel):
    """Modelo 390 year-end carry fields as one FIFO partition.

    The two AEAT annual carry-forward boxes partition the year's pending
    compensation credit governed by FIFO application netting across the whole
    ejercicio; they are NOT two independent per-period sums:

    - ``last_period_amount`` (``iva.anual.compensacion-ultimo-periodo-97``,
      AEAT box 97, "Resultado de la última autoliquidación. A compensar") is
      the credit the LAST filed period's own result generated, so the balance
      that period carried in from earlier periods stays out of it.
    - ``generated_not_in_last_amount`` (``iva.anual.compensacion-generada-ejercicio-no-97``,
      AEAT box 662) is the rest of the year's pending credit. Manual IVA 2025
      p. 279: "las cuotas a compensar generadas en el ejercicio en alguno de los
      períodos de liquidación distintos del último, cuando no estén incluidas en
      la casilla 97".

    Applied credits appear in NEITHER box. The AEAT annual identity
    ``[86] = [95] − [97] − [98] − [662]`` binds the pair: box 97 + box 662 must
    equal the year's total pending with no double-count and no drop, so
    ``total_year_remaining_amount == last_period_amount +
    generated_not_in_last_amount`` always holds.
    """

    model_config = STRICT_FROZEN_CONFIG

    filing_year: FilingYear
    last_period_amount: Decimal = Field(ge=ZERO)
    generated_not_in_last_amount: Decimal = Field(ge=ZERO)
    total_year_remaining_amount: Decimal = Field(ge=ZERO)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _partition_sums(self) -> IvaCompensationYearEndCarryPartition:
        if self.last_period_amount + self.generated_not_in_last_amount != self.total_year_remaining_amount:
            raise ValueError("last_period_amount + generated_not_in_last_amount must equal total_year_remaining_amount")
        return self


def derive_iva_compensation_year_end_carry_partition(
    report: IvaCompensationCarryForwardReport,
    period_states: tuple[IvaCompensationPeriodState, ...],
    *,
    filing_year: int,
) -> IvaCompensationYearEndCarryPartition:
    """Partition the year's pending compensation credit into the Modelo 390 annual carry ids.

    Drives BOTH year-end carry boxes from the single FIFO projection
    (``report``) plus the year's filed period states, so they partition the
    year's pending credit with no double-count and no drop (the AEAT identity).

    The discriminator between ``iva.anual.compensacion-ultimo-periodo-97``
    (AEAT box 97) and ``iva.anual.compensacion-generada-ejercicio-no-97`` (AEAT
    box 662) is what the last filed period itself generated, read from its
    ``generated_amount``. Manual IVA 2025 p. 278: of 900 pending at year end, 500
    generated in 3T and 200 in 4T, "Casilla 97: 200" and "Casilla 662: 500". The
    last period's available balance is the wrong discriminator: it also holds
    what earlier periods generated and carried in.

    A last period whose credit is requested as devolución generates nothing, so
    box 97 is zero and any other credit of the year stays in box 662.

    Returns an :class:`IvaCompensationYearEndCarryPartition`.
    """
    if not FOUR_DIGIT_YEAR_FIRST <= filing_year <= FOUR_DIGIT_YEAR_LAST:
        raise IvaCompensationYearRangeError(
            translated_message="errors.refused.refused_iva_compensation_year_range",
            context={"filing_year": filing_year, "min_year": FOUR_DIGIT_YEAR_FIRST, "max_year": FOUR_DIGIT_YEAR_LAST},
        )
    total_year_remaining = sum(
        (lot.remaining_amount for lot in report.lots if lot.source_filing_year == filing_year),
        ZERO,
    )
    year_states = sorted(
        (state for state in period_states if state.filing_year == filing_year),
        key=lambda state: iva_compensation_period_sort_key(state.period),
    )
    last_generated = year_states[-1].generated_amount if year_states else ZERO
    # Capped for a report that also holds a later year's applications, which can
    # have consumed this year's lots.
    last_period = min(last_generated, total_year_remaining)
    generated_not_in_last = total_year_remaining - last_period
    return IvaCompensationYearEndCarryPartition(
        filing_year=filing_year,
        last_period_amount=last_period,
        generated_not_in_last_amount=generated_not_in_last,
        total_year_remaining_amount=total_year_remaining,
    )


def iva_compensation_period_sort_key(period: Period) -> tuple[int, str]:
    """Order one typed IVA filing period within its filing year.

    Quarterly and monthly Modelo 303 rows remain in their established ordinal
    order. The annual ``0A`` row is deliberately ordered after every periodic
    row; its generic calendar span begins in January, so date ordering would
    incorrectly put it before the year's filings. Unsupported period families
    follow the recognised IVA filing forms without being interpreted as a
    periodic IVA declaration.
    """
    if period.is_quarterly:
        quarter_ordinal = period.quarter_ordinal
        if quarter_ordinal is None:
            raise IvaCompensationCarryForwardPolicyError(
                translated_message="errors.refused.refused_filing_calculate",
                context={"period": period.registry_token, "quarter_ordinal_present": False},
            )
        return (quarter_ordinal, period.registry_token)
    if period.kind is PeriodKind.MONTHLY:
        return (int(period.registry_token), period.registry_token)
    if period.standard_code is StandardPeriodCode.ANNUAL:
        return (_ANNUAL_SORT_RANK, period.registry_token)
    return (_OTHER_PERIOD_SORT_RANK, period.registry_token)


def expiry_review_state(
    *,
    source_filing_year: int,
    source_period: Period,
    as_of_year: int,
    operation: PinnedAuthorityOperation,
) -> IvaCompensationExpiryReviewState:
    """Use the source period's dated authority fact for coarse year review."""
    carry_window_years = resolve_iva_compensation_carry_window_years(
        effective_date=source_period.end_date,
        operation=operation,
    )
    age_years = max(0, as_of_year - source_filing_year)
    if age_years > carry_window_years:
        return IvaCompensationExpiryReviewState.EXPIRED_REVIEW_REQUIRED
    if age_years == carry_window_years:
        return IvaCompensationExpiryReviewState.EXPIRY_REVIEW_DUE
    return IvaCompensationExpiryReviewState.ACTIVE


__all__ = [
    "OPERATOR_DECLARED_PROVENANCES",
    "IvaCompensationCarryForwardLot",
    "IvaCompensationCarryForwardReport",
    "IvaCompensationExpiryReviewState",
    "IvaCompensationPeriodState",
    "IvaCompensationYearEndCarryPartition",
    "build_iva_compensation_carry_forward_report",
    "create_iva_compensation_carry_forward_lot",
    "create_iva_compensation_period_state",
    "derive_303_compensation_available",
    "derive_iva_compensation_year_end_carry_partition",
    "iva_compensation_year_opening_balance",
    "load_iva_compensation_carry_forward_lot",
    "load_iva_compensation_carry_forward_lot_json",
    "load_iva_compensation_period_state",
    "load_iva_compensation_period_state_json",
    "validate_iva_compensation_carry_forward_lot",
    "validate_iva_compensation_period_state",
]
