"""Prior-period IVA compensation evidence for the wallet gate.

Core types: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol

from ...core.modelo import Modelo
from ...core.period import Period
from ...domain.calculations.registry.bindings_previous_filing import previous_filing_observation_requirements
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.iva_compensation_annual_partition_bindings import (
    M303_COMPENSATION_AVAILABLE_CASILLA,
)
from ...domain.calculations.registry.relations import RegistryFoldRequirement
from ...domain.calculations.registry.schema import ModeloRevision, RegistrySnapshot
from ...domain.iva.refund_eligibility import (
    RefundEligibilityOutcome,
    redeme_enrolment_state,
    refund_eligibility_for_period,
)
from ...domain.iva_compensation.carry_forward import OPERATOR_DECLARED_PROVENANCES, IvaCompensationPeriodState
from ...domain.iva_compensation.reconciliation import (
    DECLARED_OPENING_BALANCE_LOCATOR_PREFIX,
    LOCAL_CALCULATION_SOURCE_KIND,
    IvaCompensationDecisionReason,
    IvaCompensationReconciliationDecision,
    is_declared_opening_balance_source,
    local_recurrence_authority_source,
)
from ...domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, WorkUnitState
from ..calculations.binding_prefill import LocalIvaCompensationRecurrence
from ..calculations.iva_compensation_history_ports import IvaCompensationHistoryRepositoryProtocol
from ..calculations.m303_carry_ingress import M303CarryIngressError, validate_normalized_m303_carry_observation_envelope
from ..calculations.observations_repository import CalculationObservationRepositoryProtocol, ObservationEnvelopePayload
from ..calculations.revision_carry_gate import revision_carry_outcome
from ..user_profile.projections import declared_redeme_enrolment

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.modelos.protocols import CalculationRevisionCatalogueRepositoryProtocol

_M303_PRIOR_COMPENSATION_BINDING_ID = "modelo-303-compensacion-pendiente-anteriores"
_M303_AVAILABLE_COMPENSATION_CASILLA_ID = M303_COMPENSATION_AVAILABLE_CASILLA

#: How a carry read from the IVA compensation history names its period. That
#: history yields a carry only for an opening balance the person declared or
#: corrected, so a source so named is that declared balance.


class _PriorPeriodCarryEvidence(NamedTuple):
    """What the wallet gate learned about the prior Modelo 303 period.

    ``recurrence`` is the usable carry projection, or ``None`` when this build
    cannot turn the stored observation into one.
    ``prior_period_observation_found`` answers the separate question of whether
    an observation for that period was persisted at all. An observation that
    exists but cannot be used still proves the period existed, so only a genuine
    absence may ground a first-period zero on the compensación.
    """

    recurrence: LocalIvaCompensationRecurrence | None
    prior_period_observation_found: bool
    local_calculation_refusal: IvaCompensationDecisionReason | None = None


class PriorModeloCalculations(Protocol):
    """The taxpayer's own calculations of earlier periods, read where nothing filed records one."""

    def latest_revision(self, modelo: str, period: Period) -> CalculationRevision | None:
        """Return the newest live calculation revision of ``modelo`` for ``period``, or ``None``."""
        ...

    def declarations(self, modelo: str) -> Mapping[Period, WorkUnit]:
        """Return the live declaration of ``modelo`` each period holds, calculated or not."""
        ...


_DEAD_REVISION_STATES: Final = frozenset(
    {CalculationRevisionState.DESCARTADO, CalculationRevisionState.PRESENTADO_SUPERSEDIDO}
)


class CataloguePriorModeloCalculations:
    """:class:`PriorModeloCalculations` over the bucket's work and calculation catalogues.

    The calculation catalogue is read once, and only when a prior period has a
    work unit to look up.
    """

    def __init__(
        self,
        *,
        work_units: WorkUnitCatalogue,
        calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
        operation: PinnedAuthorityOperation,
    ) -> None:
        """Read ``work_units`` as loaded and the calculations through ``calculation_repository`` on demand."""
        self._work_units = work_units
        self._calculation_repository = calculation_repository
        self._operation = operation
        self._revisions: dict[str, tuple[CalculationRevision, ...]] | None = None

    def latest_revision(self, modelo: str, period: Period) -> CalculationRevision | None:
        """Return the newest live calculation revision of ``modelo`` for ``period``, or ``None``."""
        unit_ids = tuple(
            unit.work_unit_id
            for unit in self._work_units.values()
            if unit.modelo == modelo and unit.period == period and unit.state is not WorkUnitState.DESCARTADO
        )
        if not unit_ids:
            return None
        revisions = self._revisions_by_work_unit()
        live = tuple(
            revision
            for unit_id in unit_ids
            for revision in revisions.get(unit_id, ())
            if revision.state not in _DEAD_REVISION_STATES
        )
        if not live:
            return None
        return max(live, key=lambda revision: (revision.created_at, revision.calculation_revision_id))

    def declarations(self, modelo: str) -> Mapping[Period, WorkUnit]:
        """Return the live declaration of ``modelo`` each period holds, calculated or not."""
        return {
            unit.period: unit
            for unit in sorted(self._work_units.values(), key=lambda unit: (unit.created_at, unit.work_unit_id))
            if unit.modelo == modelo and unit.state is not WorkUnitState.DESCARTADO
        }

    def _revisions_by_work_unit(self) -> dict[str, tuple[CalculationRevision, ...]]:
        if self._revisions is None:
            grouped: dict[str, list[CalculationRevision]] = {}
            for revision in self._calculation_repository.load(operation=self._operation).values():
                grouped.setdefault(revision.work_unit_id, []).append(revision)
            self._revisions = {unit_id: tuple(revisions) for unit_id, revisions in grouped.items()}
        return self._revisions


_NO_PRIOR_PERIOD_OBSERVATION: Final = _PriorPeriodCarryEvidence(
    recurrence=None,
    prior_period_observation_found=False,
)


def _prior_period_observation_requirement(
    snapshot: RegistrySnapshot,
    *,
    authority: GovernedFactSource,
) -> RegistryFoldRequirement | None:
    return _prior_compensation_requirement(
        snapshot.revision, filing_year=snapshot.filing_year, period=snapshot.period, authority=authority
    )


def _prior_compensation_requirement(
    revision: ModeloRevision, *, filing_year: int, period: str, authority: GovernedFactSource
) -> RegistryFoldRequirement | None:
    requirements = tuple(
        requirement
        for requirement in previous_filing_observation_requirements(
            revision,
            filing_year=filing_year,
            period=period,
        )
        if requirement.source_modelo == form_for_role("iva.periodic", authority=authority)
        and _M303_PRIOR_COMPENSATION_BINDING_ID in requirement.binding_ids
    )
    if len(requirements) != 1 or len(requirements[0].periods) != 1:
        return None
    return requirements[0]


def _prior_period_source_period(requirement: RegistryFoldRequirement) -> Period:
    return (
        requirement.filing_periods[0]
        if requirement.filing_periods
        else Period.from_year_and_code(requirement.filing_year, requirement.periods[0])
    )


def prior_compensation_source_period(
    revision: ModeloRevision, carry_period: Period, *, authority: GovernedFactSource
) -> Period | None:
    """The Modelo 303 period whose closing balance ``carry_period``'s prior compensation reads.

    It is the period an opening balance is declared for, since a period's
    declared balance is the one the period after it carries; ``revision`` is the
    edition calculating ``carry_period``, whose own requirement names it.
    ``None`` when the revision reads no single earlier period for it.

    Parameter types: ``revision`` (:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision`).
    """
    requirement = _prior_compensation_requirement(
        revision, filing_year=carry_period.filing_year, period=carry_period.registry_token, authority=authority
    )
    return None if requirement is None else _prior_period_source_period(requirement)


def _prior_period_observation_is_usable(
    payload: ObservationEnvelopePayload,
    *,
    source_period: Period,
    operation: PinnedAuthorityOperation,
) -> bool:
    observation = payload.observation
    return (
        observation.filing_year == source_period.filing_year
        and observation.period == source_period.registry_token
        and not revision_carry_outcome(payload.registry_snapshot_ref, operation=operation).refused
    )


def _validated_prior_period_observation(
    payload: ObservationEnvelopePayload,
    *,
    operation: PinnedAuthorityOperation,
) -> ObservationEnvelopePayload | None:
    try:
        return validate_normalized_m303_carry_observation_envelope(payload, operation=operation)
    except M303CarryIngressError:
        return None


def _prior_period_recurrence(
    payload: ObservationEnvelopePayload,
    *,
    source_period: Period,
) -> LocalIvaCompensationRecurrence | None:
    amount = payload.observation.casilla_values.get(_M303_AVAILABLE_COMPENSATION_CASILLA_ID)
    if amount is None:
        return None
    return LocalIvaCompensationRecurrence(
        binding_id=_M303_PRIOR_COMPENSATION_BINDING_ID,
        amount=amount,
        source_kind=str(payload.source_kind),
        source_modelo=Modelo("303").value,
        source_filing_year=source_period.filing_year,
        source_periods=(source_period,),
        source_registry_snapshot_refs=(payload.registry_snapshot_ref,),
        resolved_at=payload.captured_at,
        source_locator=(
            f"observation-envelope:{Modelo('303').value}:{source_period.filing_year}:{source_period.registry_token}"
        ),
    )


def _operator_declared_carry_evidence(
    state: IvaCompensationPeriodState | None,
    *,
    source_period: Period,
) -> _PriorPeriodCarryEvidence:
    """Project an operator-declared opening balance into prior-period evidence.

    A seeded or corrected balance predates the local filed history, so no
    observation envelope exists for its period. It is local authority, never an
    AEAT observation; any other stored history state without its envelope is
    not usable and still proves the period existed. A balance stated with no
    registry design is usable for any period.
    """
    if state is None:
        return _NO_PRIOR_PERIOD_OBSERVATION
    if state.provenance not in OPERATOR_DECLARED_PROVENANCES:
        return _PriorPeriodCarryEvidence(recurrence=None, prior_period_observation_found=True)
    outside_support = state.registry_snapshot_ref is None
    return _PriorPeriodCarryEvidence(
        recurrence=LocalIvaCompensationRecurrence(
            binding_id=_M303_PRIOR_COMPENSATION_BINDING_ID,
            amount=state.available_end_amount,
            source_kind=state.provenance.value,
            source_modelo=Modelo("303").value,
            source_filing_year=source_period.filing_year,
            source_periods=(source_period,),
            source_registry_snapshot_refs=(
                () if state.registry_snapshot_ref is None else (state.registry_snapshot_ref,)
            ),
            source_period_outside_support=outside_support,
            resolved_at=state.presented_at,
            source_locator=(
                f"{DECLARED_OPENING_BALANCE_LOCATOR_PREFIX}{source_period.filing_year}:{source_period.registry_token}"
            ),
        ),
        prior_period_observation_found=True,
    )


def declared_opening_balance_carried(
    decision: IvaCompensationReconciliationDecision, *, source_period: Period
) -> Decimal | None:
    """The opening balance the person declared for ``source_period``, when ``decision`` carries it.

    ``None`` when the carried amount comes from anything else: an AEAT wallet
    reading, a filed or calculated earlier Modelo 303, or an override. Only a
    decision that is not blocked and selected the local carry is read.
    """
    if decision.blocked or decision.selected_authority != "local_recurrence" or decision.selected_amount is None:
        return None
    declared = any(
        is_declared_opening_balance_source(source)
        and source.source_periods == (source_period,)
        and source.amount == decision.selected_amount
        for source in decision.authority_sources
    )
    return decision.selected_amount if declared else None


def _local_calculation_refusal(
    amount: Decimal,
    *,
    source_period: Period,
    profile_values: Mapping[str, str] | None,
) -> IvaCompensationDecisionReason | None:
    """Why a calculated credit of ``source_period`` cannot be carried, or ``None`` where the law leaves only carrying.

    LIVA art. 115 carries the credit in full only outside the year's last
    period and outside REDEME. Elsewhere the unfiled calculation has not made
    the choice between refund and compensation the law leaves open.
    """
    if amount <= 0:
        return None
    eligibility = refund_eligibility_for_period(
        period=source_period,
        redeme=redeme_enrolment_state(declared_redeme_enrolment(profile_values)),
    )
    if eligibility.outcome is RefundEligibilityOutcome.CARRY_FORWARD_ONLY:
        return None
    if eligibility.outcome is RefundEligibilityOutcome.UNDETERMINED_REDEME_UNSTATED:
        return IvaCompensationDecisionReason.LOCAL_CALCULATION_REDEME_UNSTATED
    return IvaCompensationDecisionReason.LOCAL_CALCULATION_REFUND_UNDECIDED


def _local_calculation_carry_evidence(
    prior_calculations: PriorModeloCalculations | None,
    *,
    source_period: Period,
    profile_values: Mapping[str, str] | None,
    authority: GovernedFactSource,
) -> _PriorPeriodCarryEvidence:
    """Project the taxpayer's calculation of ``source_period`` into evidence where nothing filed records it.

    The carried amount is that calculation's compensación disponible a final de
    periodo. It is a local calculation, never AEAT's wallet or a filed return,
    so it feeds the next period at calculation grade only.
    """
    if prior_calculations is None:
        return _NO_PRIOR_PERIOD_OBSERVATION
    modelo = form_for_role("iva.periodic", authority=authority)
    revision = prior_calculations.latest_revision(modelo, source_period)
    if revision is None:
        return _NO_PRIOR_PERIOD_OBSERVATION
    amount = revision.casilla_values.get(_M303_AVAILABLE_COMPENSATION_CASILLA_ID)
    if amount is None:
        return _PriorPeriodCarryEvidence(recurrence=None, prior_period_observation_found=True)
    return _PriorPeriodCarryEvidence(
        recurrence=LocalIvaCompensationRecurrence(
            binding_id=_M303_PRIOR_COMPENSATION_BINDING_ID,
            amount=amount,
            source_kind=LOCAL_CALCULATION_SOURCE_KIND,
            source_modelo=modelo,
            source_filing_year=source_period.filing_year,
            source_periods=(source_period,),
            source_registry_snapshot_refs=(revision.registry_snapshot_ref,),
            resolved_at=revision.updated_at,
            source_locator=(
                f"calculation-revision:{modelo}:{source_period.filing_year}:"
                f"{source_period.registry_token}:{revision.calculation_revision_id}"
            ),
        ),
        prior_period_observation_found=True,
        local_calculation_refusal=_local_calculation_refusal(
            amount, source_period=source_period, profile_values=profile_values
        ),
    )


def prior_period_carry_evidence(
    *,
    snapshot: RegistrySnapshot,
    operation: PinnedAuthorityOperation,
    repository: CalculationObservationRepositoryProtocol,
    history_repository: IvaCompensationHistoryRepositoryProtocol,
    prior_calculations: PriorModeloCalculations | None = None,
    profile_values: Mapping[str, str] | None = None,
) -> _PriorPeriodCarryEvidence:
    """Return validated filed M303 envelope recurrence, and whether one was stored.

    A prior calculation revision records a local calculation, not the filed
    declaration's disposition. It therefore cannot establish this recurrence.
    Missing, unnormalized, revision-refused, or disposition-conflicting envelopes
    yield no usable recurrence, so the wallet gate blocks rather than selecting
    an invented carry amount.

    Every case that found a stored observation and could not use it additionally
    reports it as present. Previously all of them returned a bare ``None``
    indistinguishable from a genuine absence, and the caller paired that ``None``
    with the profile's activity-start proof to reach ``first_period_zero`` -- so
    an envelope this build could not read was converted into a proven zero on the
    compensación, laundering a taxpayer's carried credit into nothing. The
    docstring claimed the gate blocked in those cases, which was true of every
    path except the one that mattered.

    Where neither a filed observation nor a declared opening balance records
    the prior period, ``prior_calculations`` supplies the taxpayer's own
    calculation of it at calculation grade, and ``profile_values`` answers the
    REDEME question that decides whether its credit may be carried.

    Takes ``snapshot`` as a :class:`RegistrySnapshot`.
    """
    requirement = _prior_period_observation_requirement(snapshot, authority=operation)
    if requirement is None:
        return _NO_PRIOR_PERIOD_OBSERVATION
    return _period_closing_balance_evidence(
        _prior_period_source_period(requirement),
        operation=operation,
        repository=repository,
        history_repository=history_repository,
        prior_calculations=prior_calculations,
        profile_values=profile_values,
    )


def _period_closing_balance_evidence(
    source_period: Period,
    *,
    operation: PinnedAuthorityOperation,
    repository: CalculationObservationRepositoryProtocol,
    history_repository: IvaCompensationHistoryRepositoryProtocol,
    prior_calculations: PriorModeloCalculations | None,
    profile_values: Mapping[str, str] | None,
) -> _PriorPeriodCarryEvidence:
    """What the profile holds about the balance ``source_period`` closed with."""
    payload = repository.load_observation(Modelo("303").value, source_period)
    if payload is None:
        declared = _operator_declared_carry_evidence(
            history_repository.load_period(source_period, operation=operation),
            source_period=source_period,
        )
        if declared.prior_period_observation_found:
            return declared
        return _local_calculation_carry_evidence(
            prior_calculations,
            source_period=source_period,
            profile_values=profile_values,
            authority=operation,
        )
    found = _PriorPeriodCarryEvidence(recurrence=None, prior_period_observation_found=True)
    if not _prior_period_observation_is_usable(
        payload,
        source_period=source_period,
        operation=operation,
    ):
        return found
    validated = _validated_prior_period_observation(payload, operation=operation)
    if validated is None:
        return found
    recurrence = _prior_period_recurrence(
        validated,
        source_period=source_period,
    )
    if recurrence is None:
        return found
    return _PriorPeriodCarryEvidence(
        recurrence=recurrence,
        prior_period_observation_found=True,
    )


class UncalculatedCarryChain(NamedTuple):
    """The earlier Modelo 303 declarations whose missing calculation stops a recorded balance from reaching a period.

    ``first_period`` is the earliest of them and ``last_period`` the one just
    before the refused declaration; ``declaration`` is the live declaration
    ``first_period`` holds, if any. ``source_period`` is the period whose
    balance ``first_period`` reads, named only where that carry waits for the
    taxpayer to state it; ``carried_amount`` is then the balance their records
    give, or ``None`` where the earlier return has still to say it.
    """

    first_period: Period
    last_period: Period
    declaration: WorkUnit | None
    source_period: Period | None = None
    carried_amount: Decimal | None = None


def _carry_waits_for_statement(evidence: _PriorPeriodCarryEvidence) -> bool:
    """Whether the period reading ``evidence`` is held until the taxpayer states its carry."""
    if evidence.local_calculation_refusal is not None:
        return True
    recurrence = evidence.recurrence
    return (
        recurrence is not None
        and recurrence.source_kind != LOCAL_CALCULATION_SOURCE_KIND
        and not is_declared_opening_balance_source(local_recurrence_authority_source(recurrence))
        and recurrence.amount != Decimal("0")
    )


def uncalculated_carry_chain(
    last_period: Period,
    *,
    operation: PinnedAuthorityOperation,
    repository: CalculationObservationRepositoryProtocol,
    history_repository: IvaCompensationHistoryRepositoryProtocol,
    prior_calculations: PriorModeloCalculations,
    profile_values: Mapping[str, str] | None,
    settled_carry_periods: frozenset[Period],
) -> UncalculatedCarryChain | None:
    """Find the first uncalculated Modelo 303 between the latest recorded balance and ``last_period``.

    ``last_period`` is the period just before the refused declaration, known to
    close with no recorded balance. The walk goes back one period at a time to
    the first whose own carry is known: decided already, as
    ``settled_carry_periods`` names, or read from an earlier period that
    closes with a balance. ``None`` when nothing earlier records one, or when
    what is recorded cannot be read.
    """
    modelo = form_for_role("iva.periodic", authority=operation)
    declarations = prior_calculations.declarations(modelo)
    recorded = (
        *(state.period for state in history_repository.list_periods(operation=operation)),
        *declarations,
        *settled_carry_periods,
    )
    earliest = min((period.start_date for period in recorded if period.kind is last_period.kind), default=None)
    period = last_period
    while earliest is not None and period.start_date >= earliest:
        if period in settled_carry_periods:
            return UncalculatedCarryChain(period, last_period, declarations.get(period))
        source_period = period.shifted(-1)
        if source_period is None:
            return None
        evidence = _period_closing_balance_evidence(
            source_period,
            operation=operation,
            repository=repository,
            history_repository=history_repository,
            prior_calculations=prior_calculations,
            profile_values=profile_values,
        )
        if evidence.recurrence is not None:
            if not _carry_waits_for_statement(evidence):
                return UncalculatedCarryChain(period, last_period, declarations.get(period))
            return UncalculatedCarryChain(
                period,
                last_period,
                declarations.get(period),
                source_period=source_period,
                carried_amount=None if evidence.local_calculation_refusal is not None else evidence.recurrence.amount,
            )
        if evidence.prior_period_observation_found:
            return None
        period = source_period
    return None
