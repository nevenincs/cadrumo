"""Backend integration for AEAT IVA wallet decisions in Modelo 303."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.calculations.binding_prefill import (
    BindingPrefillReport,
    extract_modelo_303_local_iva_compensation_recurrence,
)
from cadrumo.application.calculations.iva_compensation_history import seed_iva_compensation_period
from cadrumo.application.calculations.iva_wallet_reconciliation import reconcile_modelo_303_iva_compensation
from cadrumo.application.calculations.observations_repository import ObservationSourceKind, ResultDispositionProjection
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.iva_wallet_gate import resolve_iva_compensation_decision_for_calculation
from cadrumo.application.modelo.iva_wallet_refusal import ModeloIvaWalletReconciliationBlockedError
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.application.modelo.verification_finding_contracts import DECLARED_OPENING_BALANCE_CARRIED_KEY
from cadrumo.application.modelo.work_form_findings import ModeloFormIssue
from cadrumo.application.persistence_errors import PersistenceDegradationError
from cadrumo.application.user_profile.projections import profile_path_values_for_bucket
from cadrumo.core.observed_header_fact import ObservedHeaderFact
from cadrumo.core.period import Period
from cadrumo.core.result_disposition import ResultDisposition
from cadrumo.domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.bindings import RegistryModeloObservation
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationOverride,
    IvaCompensationReconciliationDecision,
)
from cadrumo.domain.modelos.verification_report import ModeloVerificationFinding, VerificationReport
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test
from cadrumo.entrypoints.tests.profile_persistence.iva_wallet_engine_support import (
    DECIDED_AT,
    M303_COMPENSACION_APLICADA_CASILLA,
    M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA,
    M303_DISPONIBLE_CASILLA,
    M303_POSTERIOR_CASILLA,
    M303_RESULTADO_CASILLA,
    TARGET_PERIOD,
    TARGET_YEAR,
    TAXPAYER_NIF,
    create_modelo_303_work_unit,
    modelo_303_engine_inputs,
    period,
    secure_backend,
    snapshot_303,
    store_operator_profile,
    store_operator_profile_with_tax_id,
    store_prior_303_compensation,
    wallet_observation,
    work_unit_repositories,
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

from ....application.modelo.tests.filed_observation_fixture import persist_filed_revision_observation
from .iva_wallet_engine_support import resolve_without_caller_inputs

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]


def test_wallet_capture_decision_feeds_real_modelo_303_engine_from_prior_filing_history(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test, secure_backend(tmp_path):
        store_operator_profile()
        observation_repo = CalculationObservationRepository()
        store_prior_303_compensation(observation_repo, amount=Decimal("1200.00"))
        snapshot = snapshot_303()
        local_recurrence, prefill_report = extract_modelo_303_local_iva_compensation_recurrence(
            snapshot,
            repository=observation_repo,
            captured_at=DECIDED_AT,
            iva_history_repository=IvaCompensationHistoryRepository(),
            operation=_authority_operation_for_test,
        )
        report = reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=TAXPAYER_NIF,
            wallet=wallet_observation(pending=Decimal("1200.00")),
            repository=observation_repo,
            decision_repository=IvaWalletDecisionRepository(operation=operation),
            decided_at=DECIDED_AT,
            local_recurrence=local_recurrence,
            prefill_report=prefill_report,
            operation=_authority_operation_for_test,
        )

        loaded_decision = IvaWalletDecisionRepository(operation=operation).load_decision(
            TAXPAYER_NIF,
            period(TARGET_YEAR, TARGET_PERIOD),
        )
        assert loaded_decision == report.decision
        assert report.decision.selected_authority == "aeat_wallet"
        assert report.decision.local_recurrence_amount == Decimal("1200.00")
        assert {source.source_kind for source in report.decision.authority_sources} == {
            "aeat_wallet",
            "local_recurrence",
            "filed_history_observation",
        }
        filed_history_source = next(
            source for source in report.decision.authority_sources if source.source_kind == "filed_history_observation"
        )
        assert filed_history_source.source_modelo == "303"
        assert filed_history_source.source_filing_year == TARGET_YEAR
        assert filed_history_source.source_periods == (Period.from_year_and_code(TARGET_YEAR, "1T"),)

        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        with calculation_ports_for_test(
            bucket_id=work_unit.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_121:
            seed_m303_period_cuotas(
                work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=_authority_operation_for_test
            )
            revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values=modelo_303_engine_inputs(),
                iva_compensation_decision=loaded_decision,
                filing_period_date=date(TARGET_YEAR, 6, 30),
                ports=_calculation_ports_121,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            ).revision

        assert Decimal(revision.binding_overrides["modelo-303-compensacion-pendiente-anteriores"]) == Decimal("1200.00")
        assert revision.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("1200.00")
        assert revision.casilla_values[M303_COMPENSACION_APLICADA_CASILLA] == Decimal("1000.00")
        assert revision.casilla_values[M303_POSTERIOR_CASILLA] == Decimal("200.00")
        assert revision.casilla_values[M303_RESULTADO_CASILLA] == Decimal("0.00")
        assert revision.casilla_values[M303_DISPONIBLE_CASILLA] == Decimal("200.00")
        assert any(
            obs.casilla_id == M303_COMPENSACION_APLICADA_CASILLA and obs.legal_refs and obs.source_refs
            for obs in revision.observations
        )


def test_no_seed_303_calculate_with_prior_filed_history_stays_safely_blocked(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """#50 guardrail 3 + safety: a real prior filed-history balance is NOT auto-carried.

    With a prior 303 filing leaving a 1200.00 carry-forward in the local history
    (and no caller override, no live wallet), the lazy reconcile must NOT silently
    auto-carry that filed-history-derived balance into casilla 110 — the domain
    deliberately blocks filed-history-only evidence pending explicit operator
    confirmation (it may diverge from AEAT's authoritative cartera). Calculate
    therefore refuses, NON-circularly: the operator is directed to confirm/override
    the carried amount, never auto-zeroed and never silently carried. (The genuine
    first-period-zero path above is the case that lazy-reconcile unblocks; this is
    the case it must keep gated.)
    """
    with secure_backend(tmp_path):
        store_operator_profile()
        observation_repo = CalculationObservationRepository()
        store_prior_303_compensation(observation_repo, amount=Decimal("1200.00"))
        snapshot = snapshot_303()
        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        with (
            pytest.raises(ModeloIvaWalletReconciliationBlockedError) as exc_info,
            calculation_ports_for_test(
                bucket_id=work_unit.bucket_id,
                work_unit_repository=work_repo,
                calculation_repository=calc_repo,
                bucket_event_repository=event_repo,
            ) as _calculation_ports_173,
        ):
            seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values=modelo_303_engine_inputs(),
                iva_compensation_decision=None,
                filing_period_date=date(TARGET_YEAR, 6, 30),
                ports=_calculation_ports_173,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            )

    # Blocked on the filed-history-only divergence — never silently carried.
    assert "missing" in str(exc_info.value) or exc_info.value.translated_message is not None
    # Filed history without an operator-selected authority refuses through its
    # canonical decision reason; no generic compatibility key is substituted.
    assert exc_info.value.translated_message == "application.iva_wallet.decision_reason.filed_history_requires_override"
    assert exc_info.value.context is not None
    assert exc_info.value.context["divergence"] == "filed_history_only"
    assert exc_info.value.context.get("reason")


def test_missing_wallet_filed_history_decision_blocks_real_modelo_303_engine(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test, secure_backend(tmp_path):
        store_operator_profile()
        observation_repo = CalculationObservationRepository()
        store_prior_303_compensation(observation_repo, amount=Decimal("1200.00"))
        snapshot = snapshot_303()
        local_recurrence, prefill_report = extract_modelo_303_local_iva_compensation_recurrence(
            snapshot,
            repository=observation_repo,
            captured_at=DECIDED_AT,
            iva_history_repository=IvaCompensationHistoryRepository(),
            operation=_authority_operation_for_test,
        )
        report = reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=TAXPAYER_NIF,
            wallet=None,
            repository=observation_repo,
            decision_repository=IvaWalletDecisionRepository(operation=operation),
            decided_at=DECIDED_AT,
            local_recurrence=local_recurrence,
            prefill_report=prefill_report,
            operation=_authority_operation_for_test,
        )

        assert report.decision.selected_authority == "filed_history"
        assert report.decision.divergence == "filed_history_only"
        assert report.decision.blocked is True
        assert {source.source_kind for source in report.decision.authority_sources} == {
            "local_recurrence",
            "filed_history_observation",
        }

        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        with (
            pytest.raises(
                ModeloIvaWalletReconciliationBlockedError,
                match="filed_history_requires_override",
            ) as exc_info,
            calculation_ports_for_test(
                bucket_id=work_unit.bucket_id,
                work_unit_repository=work_repo,
                calculation_repository=calc_repo,
                bucket_event_repository=event_repo,
            ) as _calculation_ports_237,
        ):
            seed_m303_period_cuotas(
                work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=_authority_operation_for_test
            )
            calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={},
                iva_compensation_decision=report.decision,
                filing_period_date=date(TARGET_YEAR, 6, 30),
                ports=_calculation_ports_237,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            )
        assert not hasattr(exc_info.value, "suggestion")
        assert (
            exc_info.value.precondition_failure.scenario_id
            == "modelo.work.calculate.iva_wallet.filed_history_requires_override"
        )
        assert len(calc_repo.load(operation=operation)) == 0


def test_a_filed_envelope_replaces_the_calculation_grade_carry_of_a_calculated_prior_303(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    taxpayer_nif = "X0001500M"
    decided_1t_at = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)
    with secure_backend(tmp_path):
        store_operator_profile_with_tax_id(taxpayer_nif)
        work_repo, calc_repo, event_repo = work_unit_repositories()
        snapshot_1t = snapshot_303(period="1T")
        work_unit_1t = create_modelo_303_work_unit(
            snapshot_1t,
            work_unit_repository=work_repo,
            clock=decided_1t_at,
            operation=operation,
        )
        with calculation_ports_for_test(
            bucket_id=work_unit_1t.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_278:
            seed_m303_period_cuotas(work_unit_1t.work_unit_id, repercutido=Decimal("84.00"), operation=operation)
            revision_1t = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_1t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=None,
                filing_period_date=date(2026, 3, 31),
                ports=_calculation_ports_278,
                clock=decided_1t_at,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_1t.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            ).revision
        assert revision_1t.casilla_values[M303_RESULTADO_CASILLA] == Decimal("84.00")
        assert revision_1t.casilla_values[M303_DISPONIBLE_CASILLA] == Decimal("0.00")

        # Before 1T is filed, its calculation feeds 2T at calculation grade.
        snapshot_2t = snapshot_303(period="2T")
        work_unit_2t = create_modelo_303_work_unit(snapshot_2t, work_unit_repository=work_repo, operation=operation)
        with calculation_ports_for_test(
            bucket_id=work_unit_2t.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_300:
            seed_m303_period_cuotas(work_unit_2t.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_2t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=None,
                filing_period_date=date(TARGET_YEAR, 6, 30),
                ports=_calculation_ports_300,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_2t.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            )
        calculated = IvaWalletDecisionRepository(operation=operation).load_decision(
            taxpayer_nif, period(TARGET_YEAR, "2T")
        )
        assert calculated is not None
        assert calculated.selected_authority == "local_calculation"
        assert calculated.selected_amount == Decimal("0.00")

        # Once 1T's filed envelope exists, recalculating 2T reads it instead.
        observation_repository = CalculationObservationRepository()
        persist_filed_revision_observation(
            revision=revision_1t,
            work_unit=work_unit_1t,
            repository=observation_repository,
            captured_at=decided_1t_at,
            result_disposition=ResultDisposition.INGRESO,
            taxpayer_nif=taxpayer_nif,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(
                objects=observation_repository.secure_object_repository
            ),
        )
        with calculation_ports_for_test(
            bucket_id=work_unit_2t.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_327:
            seed_m303_period_cuotas(work_unit_2t.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            revision_2t = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_2t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=None,
                filing_period_date=date(TARGET_YEAR, 6, 30),
                ports=_calculation_ports_327,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_2t.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            ).revision

        assert revision_2t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")
        decision = IvaWalletDecisionRepository(operation=operation).load_decision(
            taxpayer_nif,
            period(TARGET_YEAR, "2T"),
        )
        assert decision is not None
        assert decision.divergence == "local_recurrence_zero"
        assert decision.selected_amount == Decimal("0")
        assert decision.local_recurrence_amount == Decimal("0")
        assert any(
            source.source_locator == "observation-envelope:303:2026:1T"
            and source.source_periods == (period(TARGET_YEAR, "1T"),)
            for source in decision.authority_sources
        )


def test_wallet_capture_decision_feeds_real_modelo_303_engine_from_prior_year_history(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with bundled_indexed_authority().operation() as _authority_operation_for_test, secure_backend(tmp_path):
        store_operator_profile()
        observation_repo = CalculationObservationRepository()
        store_prior_303_compensation(
            observation_repo,
            amount=Decimal("450.00"),
            filing_year=2025,
            period="4T",
        )
        target_year = 2026
        target_period = "1T"
        snapshot = snapshot_303(filing_year=target_year, period=target_period)
        local_recurrence, prefill_report = extract_modelo_303_local_iva_compensation_recurrence(
            snapshot,
            repository=observation_repo,
            captured_at=DECIDED_AT,
            iva_history_repository=IvaCompensationHistoryRepository(),
            operation=_authority_operation_for_test,
        )
        report = reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=TAXPAYER_NIF,
            wallet=wallet_observation(
                pending=Decimal("450.00"),
                target_year=target_year,
                target_period=period(target_year, target_period),
                generation_year=2025,
                generation_period="4T",
            ),
            repository=observation_repo,
            decision_repository=IvaWalletDecisionRepository(operation=operation),
            decided_at=DECIDED_AT,
            local_recurrence=local_recurrence,
            prefill_report=prefill_report,
            operation=_authority_operation_for_test,
        )

        assert report.decision.selected_authority == "aeat_wallet"
        assert report.decision.local_recurrence_amount == Decimal("450.00")
        assert report.prefill_report.prefilled[0].source_filing_year == 2025
        assert report.prefill_report.prefilled[0].source_periods == ("4T",)

        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        with calculation_ports_for_test(
            bucket_id=work_unit.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_403:
            seed_m303_period_cuotas(
                work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=_authority_operation_for_test
            )
            revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=report.decision,
                filing_period_date=date(2026, 3, 31),
                ports=_calculation_ports_403,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            ).revision

        assert revision.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("450.00")
        assert revision.casilla_values[M303_COMPENSACION_APLICADA_CASILLA] == Decimal("450.00")
        assert revision.casilla_values[M303_RESULTADO_CASILLA] == Decimal("550.00")
        assert revision.casilla_values[M303_DISPONIBLE_CASILLA] == Decimal("0.00")


def _calculate_credit_1t(
    *,
    taxpayer_nif: str,
    operation: PinnedAuthorityOperation,
):
    """Produce a real negative 1T calculation whose filing disposition decides carry."""
    store_operator_profile_with_tax_id(taxpayer_nif)
    work_repo, calc_repo, event_repo = work_unit_repositories()
    snapshot = snapshot_303(period="1T")
    work_unit = create_modelo_303_work_unit(snapshot, work_unit_repository=work_repo, operation=operation)
    with calculation_ports_for_test(
        bucket_id=work_unit.bucket_id,
        work_unit_repository=work_repo,
        calculation_repository=calc_repo,
        bucket_event_repository=event_repo,
    ) as _calculation_ports_435:
        seed_m303_period_cuotas(work_unit.work_unit_id, soportado=M303_LEDGER_CUOTA, operation=operation)
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            actor="operator",
            casilla_inputs={},
            binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
            iva_compensation_decision=None,
            filing_period_date=date(2026, 3, 31),
            ports=_calculation_ports_435,
            clock=DECIDED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period, reference="test:iva-wallet-engine-integration", operation=operation
            ),
        ).revision
    assert revision.casilla_values[M303_DISPONIBLE_CASILLA] > Decimal("0")
    return work_unit, revision, work_repo, calc_repo, event_repo


def _official_303_envelope(
    repository: CalculationObservationRepository,
    *,
    revision,
    work_unit,
    declaration_type: ResultDisposition,
    stamped_revision_id: str | None,
    result_disposition: ResultDisposition | None = None,
) -> None:
    """Persist canonical evidence, then inject the requested read-side mutation."""
    source_headers = (
        ObservedHeaderFact(
            header_key="filing.result_disposition",
            value=declaration_type.value,
            source_artefact_kind="submitted_file",
            source_locator=(f"modelo-303-fichero-boe:modelo-303-page-01:declaration-type:{declaration_type.value}"),
        ),
    )
    observation = RegistryModeloObservation(
        modelo="303",
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
        observations=revision.observations,
    )
    with bundled_indexed_authority().operation() as operation:
        prepared = repository.prepare_observation_envelope(
            observation,
            source_kind=ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
            captured_at=DECIDED_AT,
            stamped_revision_id=work_unit.revision_id,
            source_headers=source_headers,
            operation=operation,
        )
    mutated = prepared.model_copy(
        update={
            "stamped_revision_id": stamped_revision_id,
            **(
                {
                    "result_disposition": ResultDispositionProjection(
                        disposition=result_disposition,
                        provenance_kind="source_header",
                        provenance_locator="test:conflicting-official-disposition",
                    ),
                }
                if result_disposition is not None
                else {}
            ),
        }
    )
    repository.save(mutated)


def _mutate_stored_local_303_envelope(
    repository: CalculationObservationRepository,
    *,
    work_unit,
    stamped_revision_id: str | None,
    result_disposition: ResultDisposition | None = None,
) -> None:
    """Corrupt the pending-local envelope a wallet decision was built from.

    A pending local filing is the effective layer over any official evidence,
    so the read-side mutation has to land on that envelope to reach the replay.
    """
    layers = repository.load_observation_layers("303", work_unit.period)
    stored = layers.pending_local
    assert stored is not None, "the filed revision must have written its pending-local envelope"
    update: dict[str, object] = {"stamped_revision_id": stamped_revision_id}
    if result_disposition is not None:
        update["result_disposition"] = ResultDispositionProjection(
            disposition=result_disposition,
            provenance_kind="source_header",
            provenance_locator="test:conflicting-local-disposition",
        )
    repository.save(stored.model_copy(update=update))


def test_refunded_filed_envelope_feeds_zero_to_wallet_and_never_reappears(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A filed D credit reaches later wallet decisions only as zero recurrence."""
    taxpayer_nif = TAXPAYER_NIF
    with secure_backend(tmp_path):
        work_unit_1t, revision_1t, work_repo, calc_repo, event_repo = _calculate_credit_1t(
            taxpayer_nif=taxpayer_nif, operation=operation
        )
        observations = CalculationObservationRepository()
        persist_filed_revision_observation(
            revision=revision_1t,
            work_unit=work_unit_1t,
            repository=observations,
            captured_at=DECIDED_AT,
            result_disposition=ResultDisposition.DEVOLUCION,
            taxpayer_nif=taxpayer_nif,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(
                objects=observations.secure_object_repository
            ),
        )

        work_unit_2t = create_modelo_303_work_unit(
            snapshot_303(period="2T"),
            work_unit_repository=work_repo,
            operation=operation,
        )
        with calculation_ports_for_test(
            bucket_id=work_repo.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_525:
            seed_m303_period_cuotas(work_unit_2t.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            revision_2t = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_2t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=None,
                filing_period_date=date(TARGET_YEAR, 6, 30),
                ports=_calculation_ports_525,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_2t.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            ).revision
        persist_filed_revision_observation(
            revision=revision_2t,
            work_unit=work_unit_2t,
            repository=observations,
            captured_at=DECIDED_AT,
            result_disposition=ResultDisposition.INGRESO,
            taxpayer_nif=taxpayer_nif,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(
                objects=observations.secure_object_repository
            ),
        )

        work_unit_3t = create_modelo_303_work_unit(
            snapshot_303(period="3T"),
            work_unit_repository=work_repo,
            operation=operation,
        )
        with calculation_ports_for_test(
            bucket_id=work_repo.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_555:
            seed_m303_period_cuotas(work_unit_3t.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            revision_3t = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_3t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=None,
                filing_period_date=date(2026, 9, 30),
                ports=_calculation_ports_555,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_3t.period, reference="test:iva-wallet-engine-integration", operation=operation
                ),
            ).revision

        decisions = IvaWalletDecisionRepository(operation=operation)
        decision_2t = decisions.load_decision(taxpayer_nif, period(2026, "2T"))
        decision_3t = decisions.load_decision(taxpayer_nif, period(2026, "3T"))

    assert revision_2t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")
    assert revision_3t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")
    assert decision_2t is not None and decision_3t is not None
    assert decision_2t.selected_amount == decision_2t.local_recurrence_amount == Decimal("0")
    assert decision_3t.selected_amount == decision_3t.local_recurrence_amount == Decimal("0")


def test_compensated_filed_envelope_reports_its_validated_credit_to_wallet(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """The same real credit is non-zero only when its filed envelope elects C."""
    taxpayer_nif = TAXPAYER_NIF
    with secure_backend(tmp_path):
        work_unit, revision, work_repo, _, _ = _calculate_credit_1t(taxpayer_nif=taxpayer_nif, operation=operation)
        persisted_credit = revision.casilla_values[M303_DISPONIBLE_CASILLA]
        observations = CalculationObservationRepository()
        persist_filed_revision_observation(
            revision=revision,
            work_unit=work_unit,
            repository=observations,
            captured_at=DECIDED_AT,
            result_disposition=ResultDisposition.COMPENSACION,
            taxpayer_nif=taxpayer_nif,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(
                objects=observations.secure_object_repository
            ),
        )
        target = create_modelo_303_work_unit(
            snapshot_303(period="2T"), work_unit_repository=work_repo, operation=operation
        )
        with bundled_indexed_authority().operation() as operation:
            decision = resolve_without_caller_inputs(
                target,
                snapshot=snapshot_303(period="2T"),
                operation=operation,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=observations,
            )

    assert decision is not None
    assert decision.selected_amount == decision.local_recurrence_amount == persisted_credit
    assert decision.blocked is True
    assert decision.divergence == "wallet_missing"
    assert any(
        source.source_locator == "observation-envelope:303:2026:1T" and source.amount == persisted_credit
        for source in decision.authority_sources
    )


def test_official_and_local_refund_envelopes_feed_the_same_wallet_recurrence(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """Official-pull and local-filing provenance share the exact D wallet result."""
    decisions = []
    for source_kind, taxpayer_nif in (("official", TAXPAYER_NIF), ("local", TAXPAYER_NIF)):
        with secure_backend(tmp_path / source_kind):
            work_unit, revision, work_repo, _, _ = _calculate_credit_1t(taxpayer_nif=taxpayer_nif, operation=operation)
            observations = CalculationObservationRepository()
            if source_kind == "official":
                _official_303_envelope(
                    observations,
                    revision=revision,
                    work_unit=work_unit,
                    declaration_type=ResultDisposition.DEVOLUCION,
                    stamped_revision_id=work_unit.revision_id,
                )
            else:
                persist_filed_revision_observation(
                    revision=revision,
                    work_unit=work_unit,
                    repository=observations,
                    captured_at=DECIDED_AT,
                    result_disposition=ResultDisposition.DEVOLUCION,
                    taxpayer_nif=taxpayer_nif,
                    iva_compensation_history_repository=IvaCompensationHistoryRepository(
                        objects=observations.secure_object_repository
                    ),
                )
            target = create_modelo_303_work_unit(
                snapshot_303(period="2T"), work_unit_repository=work_repo, operation=operation
            )
            with bundled_indexed_authority().operation() as operation:
                decision = resolve_without_caller_inputs(
                    target,
                    snapshot=snapshot_303(period="2T"),
                    operation=operation,
                    repository=IvaWalletDecisionRepository(operation=operation),
                    observation_repository=observations,
                )
            assert decision is not None
            decisions.append((decision.selected_amount, decision.local_recurrence_amount, decision.blocked))

    assert decisions == [(Decimal("0"), Decimal("0"), False), (Decimal("0"), Decimal("0"), False)]


@pytest.mark.parametrize(
    ("stamped_revision_id", "result_disposition"),
    [
        ("unrelated-stale-revision", None),
        (None, ResultDisposition.COMPENSACION),
    ],
)
def test_wallet_refuses_revision_mismatched_or_header_conflicting_official_envelope(
    tmp_path: Path,
    stamped_revision_id: str | None,
    result_disposition: ResultDisposition | None,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """A stale calculation cannot rescue official D evidence that the envelope rejects."""
    taxpayer_nif = TAXPAYER_NIF
    with secure_backend(tmp_path):
        work_unit, revision, work_repo, _, _ = _calculate_credit_1t(taxpayer_nif=taxpayer_nif, operation=operation)
        observations = CalculationObservationRepository()
        _official_303_envelope(
            observations,
            revision=revision,
            work_unit=work_unit,
            declaration_type=ResultDisposition.DEVOLUCION,
            stamped_revision_id=stamped_revision_id,
            result_disposition=result_disposition,
        )
        target = create_modelo_303_work_unit(
            snapshot_303(period="2T"), work_unit_repository=work_repo, operation=operation
        )
        with bundled_indexed_authority().operation() as operation:
            if stamped_revision_id is None:
                with pytest.raises(PersistenceDegradationError) as refusal:
                    resolve_without_caller_inputs(
                        target,
                        snapshot=snapshot_303(period="2T"),
                        operation=operation,
                        repository=IvaWalletDecisionRepository(operation=operation),
                        observation_repository=observations,
                    )
                assert isinstance(refusal.value.__cause__, ValidationError)
                assert "stamped_revision_id" in str(refusal.value.__cause__)
                return
            decision = resolve_without_caller_inputs(
                target,
                snapshot=snapshot_303(period="2T"),
                operation=operation,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=observations,
            )

    assert decision is not None
    assert decision.selected_amount is None
    assert decision.local_recurrence_amount is None
    assert decision.divergence == "missing"
    assert decision.blocked is True


@pytest.mark.parametrize(
    "prior_disposition",
    [ResultDisposition.DEVOLUCION, ResultDisposition.COMPENSACION],
)
@pytest.mark.parametrize("mutation", ["stale_stamp", "header_conflict"])
def test_normal_wallet_replay_revalidates_prior_envelope_recurrence(
    tmp_path: Path, prior_disposition: ResultDisposition, mutation: str, *, operation: PinnedAuthorityOperation
) -> None:
    """Neither a zero D decision nor a non-zero C decision outlives bad source evidence."""
    taxpayer_nif = TAXPAYER_NIF
    with secure_backend(tmp_path):
        work_unit, revision, work_repo, _, _ = _calculate_credit_1t(taxpayer_nif=taxpayer_nif, operation=operation)
        observations = CalculationObservationRepository()
        persist_filed_revision_observation(
            revision=revision,
            work_unit=work_unit,
            repository=observations,
            captured_at=DECIDED_AT,
            result_disposition=prior_disposition,
            taxpayer_nif=taxpayer_nif,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(
                objects=observations.secure_object_repository
            ),
        )
        target = create_modelo_303_work_unit(
            snapshot_303(period="2T"), work_unit_repository=work_repo, operation=operation
        )
        with bundled_indexed_authority().operation() as operation:
            initial = resolve_without_caller_inputs(
                target,
                snapshot=snapshot_303(period="2T"),
                operation=operation,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=observations,
            )
        assert initial is not None
        assert any(source.source_locator == "observation-envelope:303:2026:1T" for source in initial.authority_sources)

        conflicting = (
            ResultDisposition.DEVOLUCION
            if prior_disposition is ResultDisposition.COMPENSACION
            else ResultDisposition.COMPENSACION
        )
        if mutation == "stale_stamp":
            _mutate_stored_local_303_envelope(
                observations,
                work_unit=work_unit,
                stamped_revision_id="unrelated-stale-revision",
            )
        else:
            _mutate_stored_local_303_envelope(
                observations,
                work_unit=work_unit,
                stamped_revision_id=work_unit.revision_id,
                result_disposition=conflicting,
            )

        with bundled_indexed_authority().operation() as operation:
            replayed = resolve_iva_compensation_decision_for_calculation(
                target,
                snapshot=snapshot_303(period="2T"),
                operation=operation,
                supplied_decision=None,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=observations,
                history_repository=IvaCompensationHistoryRepository(),
                binding_values=None,
                backend_binding_values=None,
                casilla_inputs=None,
                backend_casilla_inputs=None,
                profile_values=profile_path_values_for_bucket(target.bucket_id, operation=operation),
            )

    assert replayed is not None
    assert isinstance(replayed, IvaCompensationReconciliationDecision)
    assert replayed.selected_amount is None
    assert replayed.local_recurrence_amount is None
    assert replayed.divergence == "missing"
    assert replayed.blocked is True


def test_normal_wallet_replay_preserves_override_with_envelope_like_locator(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A taxpayer override never becomes envelope recurrence from its free-form locator."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        taxpayer_nif = TAXPAYER_NIF
        with secure_backend(tmp_path):
            store_operator_profile_with_tax_id(taxpayer_nif)
            work_repo, _, _ = work_unit_repositories()
            snapshot = snapshot_303(period="2T")
            target = create_modelo_303_work_unit(snapshot, work_unit_repository=work_repo, operation=operation)
            local_recurrence, prefill_report = (None, BindingPrefillReport(prefilled=(), binding_values={}))
            observation_repository = CalculationObservationRepository()
            decision = reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=taxpayer_nif,
                wallet=None,
                repository=observation_repository,
                decision_repository=IvaWalletDecisionRepository(operation=operation),
                override=IvaCompensationOverride(
                    amount=Decimal("42"),
                    operator_explanation="Taxpayer reviewed the prior IVA compensation evidence.",
                    evidence_locator="observation-envelope:taxpayer-attestation",
                    recorded_at=DECIDED_AT,
                ),
                decided_at=DECIDED_AT,
                local_recurrence=local_recurrence,
                prefill_report=prefill_report,
                operation=_authority_operation_for_test,
            ).decision

            replayed = resolve_iva_compensation_decision_for_calculation(
                target,
                snapshot=snapshot,
                operation=_authority_operation_for_test,
                supplied_decision=None,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=observation_repository,
                history_repository=IvaCompensationHistoryRepository(),
                binding_values=None,
                backend_binding_values=None,
                casilla_inputs=None,
                backend_casilla_inputs=None,
                profile_values=profile_path_values_for_bucket(target.bucket_id, operation=operation),
            )

        assert decision.selected_authority == "taxpayer_override"
        assert replayed == decision


@pytest.mark.parametrize(("age_days", "blocked"), [(31, False), (32, True)])
def test_persisted_wallet_refresh_uses_the_supplied_evaluation_instant(
    tmp_path: Path, operation: PinnedAuthorityOperation, age_days: int, blocked: bool
) -> None:
    with secure_backend(tmp_path):
        store_operator_profile()
        snapshot = snapshot_303()
        observations = CalculationObservationRepository()
        decisions = IvaWalletDecisionRepository(operation=operation)
        reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=TAXPAYER_NIF,
            wallet=wallet_observation(pending=Decimal("1200.00")),
            repository=observations,
            decision_repository=decisions,
            decided_at=DECIDED_AT,
            local_recurrence=None,
            prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
            operation=operation,
        )
        work_repo, _, _ = work_unit_repositories()
        target = create_modelo_303_work_unit(snapshot, work_unit_repository=work_repo, operation=operation)
        evaluated_at = DECIDED_AT + timedelta(days=age_days)
        refreshed = resolve_iva_compensation_decision_for_calculation(
            target,
            snapshot=snapshot,
            operation=operation,
            supplied_decision=None,
            repository=decisions,
            observation_repository=observations,
            history_repository=IvaCompensationHistoryRepository(),
            binding_values=None,
            backend_binding_values=None,
            casilla_inputs=None,
            backend_casilla_inputs=None,
            profile_values=profile_path_values_for_bucket(target.bucket_id, operation=operation),
            evaluated_at=evaluated_at,
        )
        assert isinstance(refreshed, IvaCompensationReconciliationDecision)
        assert refreshed.blocked is blocked
        assert refreshed.stale_wallet is blocked
        assert refreshed.wallet_captured_at == DECIDED_AT
        if blocked:
            assert refreshed.selected_amount is None
            assert refreshed.reason_identity == "stale_wallet_no_local_recurrence"
        else:
            assert refreshed.selected_amount == Decimal("1200.00")


_CARRIED_ZERO_KEY = "application.modelo.findings.cross_period_zero_value_previous_filing"


def _calculate_and_verify_2t(
    *, work_repo, calc_repo, event_repo, operation: PinnedAuthorityOperation
) -> VerificationReport:
    """Calculate the 2T return against the stored 1T carry, then check it."""
    work_unit = create_modelo_303_work_unit(
        snapshot_303(period="2T"), work_unit_repository=work_repo, operation=operation
    )
    with calculation_ports_for_test(
        bucket_id=work_repo.bucket_id,
        work_unit_repository=work_repo,
        calculation_repository=calc_repo,
        bucket_event_repository=event_repo,
    ) as ports:
        seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            actor="operator",
            casilla_inputs={},
            binding_values=modelo_303_engine_inputs(),
            iva_compensation_decision=None,
            filing_period_date=date(TARGET_YEAR, 6, 30),
            ports=ports,
            clock=DECIDED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period, reference="test:iva-wallet-engine-integration", operation=operation
            ),
        ).revision
    assert revision.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")
    with bundled_indexed_authority().operation() as verify_operation:
        return verify_modelo_revision_with_preconditions(
            revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="operator",
            workflow_profile=workflow_profile(TAXPAYER_NIF),
            settings=ready_clave_settings(TAXPAYER_NIF),
            clock=DECIDED_AT,
            operator_scope_ports=build_operator_scope_ports(),
            operation=verify_operation,
        ).report


def _findings_keyed(report: VerificationReport, key: str) -> list[ModeloVerificationFinding]:
    return [finding for finding in report.findings if finding.message_locale_key == key]


def test_a_carried_zero_the_person_declared_is_named_as_their_opening_balance(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A zero carried from an opening balance the person declared is not said to come from an earlier return.

    No Modelo 303 for 1T exists: the zero is the person's own statement (LIVA
    art. 99 Cinco carries the balance; the person declared it), so checking 2T
    names it as their declared opening balance and asks them to check that figure.
    """
    with secure_backend(tmp_path):
        store_operator_profile()
        seed_iva_compensation_period(
            taxpayer_nif=TAXPAYER_NIF,
            period=period(TARGET_YEAR, "1T"),
            amount=Decimal("0"),
            seeded_at=DECIDED_AT,
            repository=IvaCompensationHistoryRepository(),
            operation=operation,
        )
        work_repo, calc_repo, event_repo = work_unit_repositories()
        report = _calculate_and_verify_2t(
            work_repo=work_repo, calc_repo=calc_repo, event_repo=event_repo, operation=operation
        )

    assert _findings_keyed(report, _CARRIED_ZERO_KEY) == []
    (declared,) = _findings_keyed(report, DECLARED_OPENING_BALANCE_CARRIED_KEY)
    facts = declared.message_facts
    assert (facts["source_modelo"], facts["source_filing_year"], facts["source_period"]) == ("303", TARGET_YEAR, "1T")
    assert (facts["target_filing_year"], facts["target_period"]) == (TARGET_YEAR, "2T")
    assert Decimal(str(facts["value"])) == Decimal("0")
    assert (
        ModeloFormIssue(finding=declared).action_locale_key
        == "application.modelo.work_form.finding_action.check_declared_opening_balance"
    )


def test_a_zero_an_earlier_filed_return_carried_is_not_named_as_a_declared_balance(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A zero a filed 1T return passed on keeps the earlier-return wording.

    The 1T return asked for a refund (LIVA art. 115), so nothing carries; that
    zero comes from a real declaration, never from a balance the person declared.
    """
    with secure_backend(tmp_path):
        work_unit_1t, revision_1t, work_repo, calc_repo, event_repo = _calculate_credit_1t(
            taxpayer_nif=TAXPAYER_NIF, operation=operation
        )
        observations = CalculationObservationRepository()
        persist_filed_revision_observation(
            revision=revision_1t,
            work_unit=work_unit_1t,
            repository=observations,
            captured_at=DECIDED_AT,
            result_disposition=ResultDisposition.DEVOLUCION,
            taxpayer_nif=TAXPAYER_NIF,
            iva_compensation_history_repository=IvaCompensationHistoryRepository(
                objects=observations.secure_object_repository
            ),
        )
        report = _calculate_and_verify_2t(
            work_repo=work_repo, calc_repo=calc_repo, event_repo=event_repo, operation=operation
        )

    assert _findings_keyed(report, DECLARED_OPENING_BALANCE_CARRIED_KEY) == []
    assert len(_findings_keyed(report, _CARRIED_ZERO_KEY)) == 1
