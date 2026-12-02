"""Whether the IVA wallet would refuse calculating a Modelo 303, found without writing anything.

The declaration's form names what calculating would be refused for before the
filer asks. For the wallet it runs the calculation's own wallet gate over the
inputs a recalculation replays, against a view of the wallet decisions that
records nothing, so the hold and the refusal are the same judgement.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...core.authority_grade import RegistryAuthorityGrade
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

if TYPE_CHECKING:
    from datetime import datetime

    from ...core.period import Period
    from ...domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
    from ...domain.modelos.work_unit import WorkUnit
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
    evaluated_at: datetime,
) -> ModeloIvaWalletReconciliationBlockedError | None:
    """The refusal the wallet gate would give calculating ``work_unit`` now, or ``None`` when it would pass.

    The inputs are those a recalculation replays from the declaration's
    current calculation, none for one never calculated. A carry the filer
    stated on the declaration is recorded by the calculation itself as the
    period's override, so a declaration stating one is not held here.
    """
    if work_unit.modelo != form_for_role("iva.periodic"):
        return None
    operation = ports.operation
    snapshot = resolve_registry_snapshot_for_work_unit(
        work_unit, grade=RegistryAuthorityGrade.CALCULATION, operation=operation
    )
    head_id = work_unit.current_calculation_revision_id
    head = None if head_id is None else ports.calculation_repository.load(operation=operation).get(head_id)
    replay = caller_context_calculation_inputs(caller_context_of(head), revision=snapshot.revision)
    owned = iva_wallet_owned_binding_ids_for_revision(modelo_id=str(work_unit.modelo), revision_id=snapshot.revision.id)
    if any(binding_id in replay.value_attestations for binding_id in owned):
        return None
    profile_values = record_to_path_values(profile.record)
    casilla_inputs = dict(replay.casilla_inputs)
    binding_values = dict(replay.binding_values)
    try:
        with iva_wallet_door(work_unit.work_unit_id):
            decision = resolve_iva_compensation_decision_for_calculation(
                work_unit,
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
                prior_calculations=CataloguePriorModeloCalculations(
                    work_units=ports.work_unit_repository.load(),
                    calculation_repository=ports.calculation_repository,
                    operation=operation,
                ),
            )
            apply_iva_compensation_decision_binding(
                work_unit.modelo,
                work_unit.filing_year,
                work_unit.period,
                bucket_id=work_unit.bucket_id,
                revision=snapshot.revision,
                taxpayer_nif=taxpayer_nif_from_path_values(profile_values),
                casilla_inputs=casilla_inputs,
                backend_casilla_inputs={},
                caller_binding_values=binding_values,
                backend_binding_values={},
                decision=decision,
            )
    except ModeloIvaWalletReconciliationBlockedError as refusal:
        return refusal
    return None


__all__ = ["iva_wallet_calculation_refusal"]
