"""Lifecycle-gate coverage for AEAT IVA wallet decisions in Modelo 303."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.calculations.binding_prefill import BindingPrefillReport
from cadrumo.application.calculations.iva_wallet_reconciliation import reconcile_modelo_303_iva_compensation
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.filing_actions import file_modelo_revision
from cadrumo.application.modelo.iva_wallet_gate import (
    require_persisted_iva_compensation_decision_matches_revision,
    resolve_iva_compensation_decision_for_calculation,
)
from cadrumo.application.modelo.iva_wallet_refusal import ModeloIvaWalletReconciliationBlockedError
from cadrumo.application.modelo.lifecycle_clock_gate import ModeloLifecycleClockPrecedesError
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.application.operations.next_step import OperationOpenIvaWalletOpeningBalanceStepV1
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.time.clock import frozen_clock
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
from cadrumo.entrypoints.adapter_composition_work_ports import build_calculation_action_ports, build_filing_action_ports
from cadrumo.entrypoints.tests.profile_persistence.iva_wallet_engine_support import (
    DECIDED_AT,
    M303_COMPENSACION_APLICADA_CASILLA,
    M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA,
    M303_POSTERIOR_CASILLA,
    M303_RESULTADO_CASILLA,
    TAXPAYER_NIF,
    save_wallet_gate_decision,
    secure_backend,
    snapshot_303,
    store_operator_profile,
    store_operator_profile_with_tax_id,
    wallet_observation,
    work_unit_and_revision_for_wallet_gate,
    work_unit_repositories_with_modelo_303_work_unit,
    workflow_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.m303_annual_ledger_support import (
    M303_LEDGER_CUOTA,
    seed_m303_period_cuotas,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)
from cadrumo.tests.env_scope import ready_clave_settings

from ....adapters.persistence.profile.tests.wallet_history import load_decision_history

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()


pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _reconcile_modelo_303_iva_compensation(snapshot: Any, **kwargs: Any) -> Any:
    with bundled_indexed_authority().operation() as operation:
        kwargs.setdefault("decision_repository", IvaWalletDecisionRepository(operation=operation))
    with bundled_indexed_authority().operation() as operation:
        return reconcile_modelo_303_iva_compensation(snapshot, operation=operation, **kwargs)


def _calculate_modelo_revision(work_unit_id: str, **kwargs: Any) -> Any:
    repository = kwargs.pop("work_unit_repository", None)
    for key in ("calculation_repository", "bucket_event_repository"):
        kwargs.pop(key, None)
    with bundled_indexed_authority().operation() as operation:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit_id,
            ports=build_calculation_action_ports(bucket_id=repository.bucket_id, operation=operation),
            **kwargs,
        ).revision


def _verify_modelo_revision(calculation_revision_id: str, **kwargs: Any) -> Any:
    for key in ("work_unit_repository", "calculation_repository", "filing_repository", "bucket_event_repository"):
        kwargs.pop(key, None)
    with bundled_indexed_authority().operation() as operation:
        kwargs.setdefault("certificate_secret_backend_factory", build_test_certificate_secret_backend_factory())
        kwargs.setdefault("verification_repositories", build_test_verification_repository_bundle())
        return verify_modelo_revision_with_preconditions(calculation_revision_id, operation=operation, **kwargs).report


def _require_persisted_iva_compensation_decision_matches_revision(work_unit: Any, revision: Any, **kwargs: Any) -> Any:
    with bundled_indexed_authority().operation() as operation:
        kwargs.setdefault("repository", IvaWalletDecisionRepository(operation=operation))
    with bundled_indexed_authority().operation() as operation:
        return require_persisted_iva_compensation_decision_matches_revision(
            work_unit,
            revision,
            operation=operation,
            observation_repository=CalculationObservationRepository(),
            history_repository=IvaCompensationHistoryRepository(),
            **kwargs,
        )


def test_grounded_first_period_zero_decision_feeds_real_modelo_303_engine_and_lifecycle_gate(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    taxpayer_nif = "12345678Z"
    with frozen_clock(DECIDED_AT), secure_backend(tmp_path):
        store_operator_profile_with_tax_id(taxpayer_nif)
        snapshot = snapshot_303(period="1T")
        report = _reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=taxpayer_nif,
            wallet=None,
            repository=CalculationObservationRepository(),
            decided_at=DECIDED_AT,
            treat_absent_recurrence_as_first_period=True,
            local_recurrence=None,
            prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
        )

        assert report.decision.selected_authority == "local_recurrence"
        assert report.decision.selected_amount == Decimal("0")
        assert report.decision.divergence == "first_period_zero"
        assert report.decision.blocked is False
        assert {source.source_kind for source in report.decision.authority_sources} == {"local_recurrence"}

        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
        revision = _calculate_modelo_revision(
            work_unit.work_unit_id,
            actor="operator",
            casilla_inputs={},
            binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
            iva_compensation_decision=report.decision,
            filing_period_date=date(2026, 3, 31),
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
            clock=DECIDED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period, reference="test:iva-wallet-engine-lifecycle-gate", operation=operation
            ),
        )
        assert Decimal(revision.binding_overrides["modelo-303-compensacion-pendiente-anteriores"]) == Decimal("0")
        assert revision.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0.00")
        assert revision.casilla_values[M303_COMPENSACION_APLICADA_CASILLA] == Decimal("0.00")
        decision = _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision)
        assert decision is not None
        assert decision.divergence == "first_period_zero"
        verification = _verify_modelo_revision(
            revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="operator",
            workflow_profile=workflow_profile(taxpayer_nif).model_copy(
                update={"activity_start_date": date(2026, 1, 1)},
            ),
            settings=ready_clave_settings(taxpayer_nif),
            clock=DECIDED_AT,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
        )
        assert verification.granted_verificado_completo is True
        assert not any(finding.kind.value == "cross_period_dependency_unclean" for finding in verification.findings)


def test_modelo_303_lifecycle_gate_requires_persisted_wallet_authority(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with frozen_clock(DECIDED_AT), secure_backend(tmp_path):
        store_operator_profile()
        work_unit, revision = work_unit_and_revision_for_wallet_gate(
            compensation_amount=Decimal("1200.00"), operation=operation
        )

        with pytest.raises(ModeloIvaWalletReconciliationBlockedError) as exc_info:
            _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision)

        assert exc_info.value.translated_message == "application.modelo.errors.iva_wallet_not_seeded"
        # The refusal names the way out: the opening balance of the period this
        # declaration carries from, the one a seed records. Without it the filer
        # has to find that entry alone.
        carried_from = work_unit.period.shifted(-1)
        assert carried_from is not None
        step = exc_info.value.operation_next_step(OutputLanguage.ES)
        assert isinstance(step, OperationOpenIvaWalletOpeningBalanceStepV1)
        assert step.modelo == str(work_unit.modelo)
        assert step.filing_year == carried_from.filing_year
        assert step.period_code == str(carried_from.code)
        assert step.words.strip() != ""
        # The refusal's verdict names the command that records it, for the revision leaves
        # (verify, file, export) as it does for the calculation.
        verdict = exc_info.value.precondition_failure.verdict
        assert verdict.action is not None
        assert verdict.action.action_id == "operator.modelo.iva_wallet.seed"
        bound = {item.argument_name: item.value for item in verdict.argument_bindings if item.value is not None}
        assert bound == {"filing_year": carried_from.filing_year, "period": carried_from.registry_token}
        assert verdict.missing_argument_names == ("amount",)


def test_modelo_303_lifecycle_gate_rejects_wallet_authority_amount_drift(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with frozen_clock(DECIDED_AT), secure_backend(tmp_path):
        store_operator_profile()
        save_wallet_gate_decision(amount=Decimal("800.00"))
        work_unit, revision = work_unit_and_revision_for_wallet_gate(
            compensation_amount=Decimal("1200.00"), operation=operation
        )

        with pytest.raises(ModeloIvaWalletReconciliationBlockedError) as exc_info:
            _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision)
        assert exc_info.value.translated_message == "application.modelo.errors.iva_wallet_amount_mismatch"
        assert exc_info.value.context is not None
        assert exc_info.value.context["divergence"] == "authority_amount_mismatch"


def test_modelo_303_lifecycle_gate_accepts_matching_wallet_authority(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with frozen_clock(DECIDED_AT), secure_backend(tmp_path):
        store_operator_profile()
        save_wallet_gate_decision(amount=Decimal("1200.00"))
        work_unit, revision = work_unit_and_revision_for_wallet_gate(
            compensation_amount=Decimal("1200.00"), operation=operation
        )

        decision = _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision)

        assert decision is not None
        assert decision.selected_authority == "aeat_wallet"


def test_wallet_only_decision_feeds_real_modelo_303_engine_and_lifecycle_gate(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with frozen_clock(DECIDED_AT), secure_backend(tmp_path):
        store_operator_profile()
        snapshot = snapshot_303()
        report = _reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=TAXPAYER_NIF,
            wallet=wallet_observation(pending=Decimal("1200.00")),
            repository=CalculationObservationRepository(),
            decided_at=DECIDED_AT,
            local_recurrence=None,
            prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
        )

        assert report.decision.selected_authority == "aeat_wallet"
        assert report.decision.divergence == "wallet_only"
        assert report.decision.blocked is False
        assert {source.source_kind for source in report.decision.authority_sources} == {"aeat_wallet"}

        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
        revision = _calculate_modelo_revision(
            work_unit.work_unit_id,
            actor="operator",
            casilla_inputs={},
            binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
            iva_compensation_decision=report.decision,
            filing_period_date=date(2026, 6, 30),
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
            clock=DECIDED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period, reference="test:iva-wallet-engine-lifecycle-gate", operation=operation
            ),
        )

        assert revision.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("1200.00")
        assert revision.casilla_values[M303_COMPENSACION_APLICADA_CASILLA] == Decimal("1000.00")
        assert revision.casilla_values[M303_POSTERIOR_CASILLA] == Decimal("200.00")
        assert revision.casilla_values[M303_RESULTADO_CASILLA] == Decimal("0.00")
        decision = _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision)
        assert decision is not None
        assert decision.divergence == "wallet_only"


@pytest.mark.parametrize("age_days", [31, 32])
def test_persisted_wallet_ages_before_lifecycle_use(
    tmp_path: Path, age_days: int, *, operation: PinnedAuthorityOperation
) -> None:
    with frozen_clock(DECIDED_AT + timedelta(days=age_days)), secure_backend(tmp_path):
        store_operator_profile()
        save_wallet_gate_decision(amount=Decimal("1200"))
        work_unit, revision = work_unit_and_revision_for_wallet_gate(
            compensation_amount=Decimal("1200"), operation=operation
        )
        if age_days == 31:
            assert _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision) is not None
        else:
            supplied = IvaWalletDecisionRepository(operation=operation).load_decision(TAXPAYER_NIF, work_unit.period)
            refreshed = resolve_iva_compensation_decision_for_calculation(
                work_unit,
                snapshot=snapshot_303(),
                operation=operation,
                supplied_decision=supplied,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=CalculationObservationRepository(),
                history_repository=IvaCompensationHistoryRepository(),
                binding_values=None,
                backend_binding_values=None,
                casilla_inputs=None,
                backend_casilla_inputs=None,
                profile_values={"identity.tax_id": TAXPAYER_NIF},
            )
            assert isinstance(refreshed, IvaCompensationReconciliationDecision) and refreshed.blocked
            with pytest.raises(ModeloIvaWalletReconciliationBlockedError):
                _require_persisted_iva_compensation_decision_matches_revision(work_unit, revision)
            decision = IvaWalletDecisionRepository(operation=operation).load_decision(TAXPAYER_NIF, work_unit.period)
            assert decision is not None and decision.stale_wallet and decision.blocked
            assert decision.wallet_captured_at == DECIDED_AT


@pytest.mark.parametrize("action", ["calculate", "verify", "file"])
def test_backdated_lifecycle_clock_refuses_before_wallet_decision_persistence(
    tmp_path: Path, action: str, *, operation: PinnedAuthorityOperation
) -> None:
    """A refused clock must not replace stale authority with a backdated fresh decision."""
    lifecycle_at = DECIDED_AT + timedelta(days=32)
    backdated_at = DECIDED_AT + timedelta(days=31)
    with frozen_clock(lifecycle_at), secure_backend(tmp_path):
        store_operator_profile()
        snapshot = snapshot_303(period="1T")
        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, clock=lifecycle_at, operation=operation
        )
        decisions = IvaWalletDecisionRepository(operation=operation)
        observations = CalculationObservationRepository()
        profile = workflow_profile().model_copy(update={"activity_start_date": date(2026, 1, 1)})
        revision = None
        verification = None
        if action != "calculate":
            fresh = _reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=TAXPAYER_NIF,
                wallet=wallet_observation(
                    pending=Decimal("0"), target_period=work_unit.period, captured_at=lifecycle_at
                ),
                repository=observations,
                decision_repository=decisions,
                decided_at=lifecycle_at,
                local_recurrence=None,
                prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
            )
            seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            revision = _calculate_modelo_revision(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=fresh.decision,
                filing_period_date=date(2026, 3, 31),
                work_unit_repository=work_repo,
                calculation_repository=calc_repo,
                bucket_event_repository=event_repo,
                clock=lifecycle_at,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:iva-wallet-backdated-clock", operation=operation
                ),
            )
            if action == "file":
                verification = _verify_modelo_revision(
                    revision.calculation_revision_id,
                    actor="operator",
                    workflow_profile=profile,
                    settings=ready_clave_settings(TAXPAYER_NIF),
                    clock=lifecycle_at,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                )
                assert verification.granted_verificado_completo is True

        # At the refused operation instant this same capture is exactly 31 days
        # old, so a misplaced wallet refresh would replace the blocked decision.
        stale = _reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=TAXPAYER_NIF,
            wallet=wallet_observation(pending=Decimal("0"), target_period=work_unit.period),
            repository=observations,
            decision_repository=decisions,
            decided_at=lifecycle_at,
            local_recurrence=None,
            prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
        ).decision
        assert stale.blocked is True and stale.stale_wallet is True
        assert stale.wallet_captured_at == DECIDED_AT
        history_before = load_decision_history(decisions, TAXPAYER_NIF, work_unit.period)
        assert decisions.load_decision(TAXPAYER_NIF, work_unit.period) == stale
        assert history_before and stale in history_before

        with pytest.raises(ModeloLifecycleClockPrecedesError) as exc_info:
            if action == "calculate":
                seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
                _calculate_modelo_revision(
                    work_unit.work_unit_id,
                    actor="operator",
                    casilla_inputs={},
                    binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                    filing_period_date=date(2026, 3, 31),
                    work_unit_repository=work_repo,
                    calculation_repository=calc_repo,
                    bucket_event_repository=event_repo,
                    clock=backdated_at,
                    filing_instance_evidence=general_m303_filing_evidence(
                        work_unit.period, reference="test:iva-wallet-backdated-clock", operation=operation
                    ),
                )
            elif action == "verify":
                assert revision is not None
                _verify_modelo_revision(
                    revision.calculation_revision_id,
                    actor="operator",
                    workflow_profile=profile,
                    settings=ready_clave_settings(TAXPAYER_NIF),
                    clock=backdated_at,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                )
            else:
                assert revision is not None and verification is not None
                file_modelo_revision(
                    revision.calculation_revision_id,
                    approved_verification_report_id=verification.verification_report_id,
                    certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    ports=build_filing_action_ports(bucket_id=work_unit.bucket_id, operation=operation),
                    actor="operator",
                    workflow_profile=profile,
                    operation=operation,
                    settings=ready_clave_settings(TAXPAYER_NIF),
                    clock=backdated_at,
                )

        assert exc_info.value.context is not None
        assert exc_info.value.context["operation"] == action
        assert decisions.load_decision(TAXPAYER_NIF, work_unit.period) == stale
        assert load_decision_history(decisions, TAXPAYER_NIF, work_unit.period) == history_before
