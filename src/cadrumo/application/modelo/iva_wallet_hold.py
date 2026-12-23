"""Whether the IVA wallet would refuse calculating a Modelo 303, found without writing anything.

The declaration's form names what calculating would be refused for before the
filer asks. For the wallet it runs the calculation's own wallet gate over the
inputs a recalculation replays, against a view of the wallet decisions that
records nothing, so the hold and the refusal are the same judgement.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from ...core.authority_grade import RegistryAuthorityGrade
from ...core.time.clock import now
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.iva_wallet_carry_targets import iva_wallet_owned_binding_ids_for_revision
from ..user_profile.projections import record_to_path_values
from .calculation_helpers import resolve_registry_snapshot_for_work_unit
from .caller_context import caller_context_calculation_inputs, caller_context_of
from .iva_wallet_binding import apply_iva_compensation_decision_binding
from .iva_wallet_gate import resolve_iva_compensation_decision_for_calculation
from .iva_wallet_prior_period import CataloguePriorModeloCalculations
from .iva_wallet_refusal import ModeloIvaWalletReconciliationBlockedError, iva_wallet_door
from .iva_wallet_values import taxpayer_nif_from_path_values
from .work_addressing import ModeloVisibleFilingTarget

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from ...core.period import Period
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from ...domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
    from ...domain.modelos.calculation_revision import CalculationRevisionCatalogue
    from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue
    from ...domain.user_profile.values import UserProfileRecord
    from ..calculations.observations_repository import (
        CalculationObservationStorageProtocol,
        IvaWalletDecisionRepositoryProtocol,
    )
    from .calculation_action_ports import CalculationActionPorts
    from .work_profile import ModeloWorkProfile


@dataclass(frozen=True, slots=True)
class _UnrecordedDecisions:
    """The profile's IVA wallet decisions, read through and never written."""

    decisions: IvaWalletDecisionRepositoryProtocol

    def load_decision(self, taxpayer_nif: str, target_period: Period) -> IvaCompensationReconciliationDecision | None:
        """Load the latest decision the profile holds for one period."""
        return self.decisions.load_decision(taxpayer_nif, target_period)

    def list_decisions(self) -> tuple[IvaCompensationReconciliationDecision, ...]:
        """List the profile's latest decisions."""
        return self.decisions.list_decisions()

    def save_decision(self, decision: IvaCompensationReconciliationDecision) -> None:
        """Record nothing: a decision the gate would save is the calculation's to save."""

    @property
    def secure_object_repository(self) -> CalculationObservationStorageProtocol:
        """The storage the decisions are read from."""
        return self.decisions.secure_object_repository


def iva_wallet_calculation_refusal(
    work_unit: WorkUnit,
    *,
    profile: ModeloWorkProfile,
    ports: CalculationActionPorts,
    calculations: CalculationRevisionCatalogue,
    work_units: WorkUnitCatalogue,
    evaluated_at: datetime,
) -> ModeloIvaWalletReconciliationBlockedError | None:
    """The refusal the wallet gate would give calculating ``work_unit`` now, or ``None`` when it would pass.

    The inputs are those a recalculation replays from the declaration's
    current calculation, none for one never calculated. A carry the filer
    stated on the declaration is recorded by the calculation itself as the
    period's override, so a declaration stating one is not held here.
    ``calculations`` and ``work_units`` are the profile's calculation and work-unit catalogues as the caller read them.
    """
    if work_unit.modelo != form_for_role("iva.periodic", authority=ports.operation):
        return None
    operation = ports.operation
    snapshot = resolve_registry_snapshot_for_work_unit(
        work_unit, grade=RegistryAuthorityGrade.CALCULATION, operation=operation
    )
    return _iva_wallet_calculation_refusal(
        snapshot,
        bucket_id=work_unit.bucket_id,
        period=work_unit.period,
        profile_values=record_to_path_values(profile.record),
        ports=ports,
        work_unit=work_unit,
        work_units=work_units,
        calculations=lambda: calculations,
        evaluated_at=evaluated_at,
    )


def iva_wallet_ready_for_calculation(
    snapshot: RegistrySnapshot,
    *,
    bucket_id: str,
    period: Period,
    record: UserProfileRecord,
    ports: CalculationActionPorts,
) -> bool:
    """Check the period's effective carry without creating work or writing a decision.

    ``snapshot`` is the period's pinned :class:`RegistrySnapshot` and ``record`` the profile's
    :class:`UserProfileRecord`.
    """
    profile_values = record_to_path_values(record)
    if taxpayer_nif_from_path_values(profile_values) is None:
        return False
    work_units = ports.work_unit_repository.load()
    work_unit = work_units.live_unit(
        bucket_id=bucket_id, modelo=snapshot.modelo.id, period=period, revision_id=snapshot.revision.id
    )
    return (
        _iva_wallet_calculation_refusal(
            snapshot,
            bucket_id=bucket_id,
            period=period,
            profile_values=profile_values,
            ports=ports,
            work_unit=work_unit,
            work_units=work_units,
            calculations=partial(ports.calculation_repository.load, operation=ports.operation),
            evaluated_at=now(),
        )
        is None
    )


def _iva_wallet_calculation_refusal(
    snapshot: RegistrySnapshot,
    *,
    bucket_id: str,
    period: Period,
    profile_values: Mapping[str, str],
    ports: CalculationActionPorts,
    work_unit: WorkUnit | None,
    work_units: WorkUnitCatalogue,
    calculations: Callable[[], CalculationRevisionCatalogue],
    evaluated_at: datetime,
) -> ModeloIvaWalletReconciliationBlockedError | None:
    operation = ports.operation
    modelo = snapshot.modelo.id
    head_id = None if work_unit is None else work_unit.current_calculation_revision_id
    head = None if head_id is None else calculations().get(head_id)
    replay = caller_context_calculation_inputs(caller_context_of(head), revision=snapshot.revision)
    owned = iva_wallet_owned_binding_ids_for_revision(
        modelo_id=modelo, revision_id=snapshot.revision.id, authority=operation
    )
    if any(binding_id in replay.value_attestations for binding_id in owned):
        return None
    casilla_inputs = dict(replay.casilla_inputs)
    binding_values = dict(replay.binding_values)
    target = ModeloVisibleFilingTarget(modelo=modelo, filing_year=snapshot.filing_year, period=period)
    try:
        with nullcontext() if work_unit is None else iva_wallet_door(work_unit.work_unit_id):
            decision = resolve_iva_compensation_decision_for_calculation(
                target,
                evaluated_at=evaluated_at,
                snapshot=snapshot,
                supplied_decision=None,
                observation_repository=ports.observation_repository,
                repository=_UnrecordedDecisions(ports.iva_compensation_decision_repository),
                history_repository=ports.iva_compensation_history_repository,
                binding_values=binding_values,
                backend_binding_values=None,
                casilla_inputs=casilla_inputs,
                backend_casilla_inputs=None,
                operation=operation,
                profile_values=profile_values,
                prior_calculations=CataloguePriorModeloCalculations(work_units=work_units, calculations=calculations),
            )
            apply_iva_compensation_decision_binding(
                modelo,
                snapshot.filing_year,
                period,
                bucket_id=bucket_id,
                revision=snapshot.revision,
                taxpayer_nif=taxpayer_nif_from_path_values(profile_values),
                casilla_inputs=casilla_inputs,
                backend_casilla_inputs={},
                caller_binding_values=binding_values,
                backend_binding_values={},
                decision=decision,
                operation=ports.operation,
            )
    except ModeloIvaWalletReconciliationBlockedError as refusal:
        return refusal
    return None


__all__ = ["iva_wallet_calculation_refusal", "iva_wallet_ready_for_calculation"]
