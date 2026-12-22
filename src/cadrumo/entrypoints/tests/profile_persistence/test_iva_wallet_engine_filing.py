"""Filing-flow coverage for AEAT IVA wallet decisions in Modelo 303."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.cross_period_seeding import seed_clean_cross_period_sources
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.calculations.binding_prefill import BindingPrefillReport
from cadrumo.application.calculations.iva_wallet_balance import query_iva_wallet_balance
from cadrumo.application.calculations.iva_wallet_reconciliation import reconcile_modelo_303_iva_compensation
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.filing_actions import file_modelo_revision
from cadrumo.application.modelo.iva_wallet_refusal import ModeloIvaWalletReconciliationBlockedError
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.config import Settings
from cadrumo.core.iva_compensation_provenance import IvaCompensationStateProvenance
from cadrumo.core.time.clock import frozen_clock
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionState
from cadrumo.domain.modelos.filing_record import (
    IvaSettlementRefundState,
    IvaSettlementSnapshot,
    ModeloRecord,
    ModeloRecordStatus,
)
from cadrumo.entrypoints.adapter_composition_work_ports import build_filing_action_ports
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test
from cadrumo.entrypoints.tests.profile_persistence.iva_wallet_engine_support import (
    BUCKET_ID,
    DECIDED_AT,
    M303_DISPONIBLE_CASILLA,
    M303_RESULTADO_CASILLA,
    TARGET_PERIOD,
    TARGET_YEAR,
    create_modelo_303_work_unit,
    modelo_303_engine_inputs,
    period,
    secure_backend,
    snapshot_303,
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

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


_FILING_WALLET_CAPTURED_AT = datetime(2026, 7, 15, 8, 0, 0, tzinfo=UTC)


def test_wallet_only_modelo_303_can_be_locally_filed_with_real_clave_provider_preflight(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    taxpayer_nif = "X0001500M"
    with frozen_clock(_FILING_WALLET_CAPTURED_AT), secure_backend(tmp_path):
        store_operator_profile_with_tax_id(taxpayer_nif)
        snapshot = snapshot_303()
        with bundled_indexed_authority().operation() as operation:
            report = reconcile_modelo_303_iva_compensation(
                snapshot,
                taxpayer_nif=taxpayer_nif,
                wallet=wallet_observation(
                    pending=Decimal("1200.00"), taxpayer_nif=taxpayer_nif, captured_at=_FILING_WALLET_CAPTURED_AT
                ),
                repository=CalculationObservationRepository(),
                decision_repository=IvaWalletDecisionRepository(operation=operation),
                decided_at=_FILING_WALLET_CAPTURED_AT,
                local_recurrence=None,
                prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
                operation=operation,
            )
        assert report.decision.selected_authority == "aeat_wallet"
        assert report.decision.divergence == "wallet_only"

        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        filing_repo = ModeloRecordCatalogueRepository()
        with calculation_ports_for_test(
            bucket_id=BUCKET_ID,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_97:
            seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={
                    "iva.prorrata-volumen-con-derecho": Decimal("100.00"),
                    "iva.prorrata-volumen-total": Decimal("100.00"),
                },
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                # Calculated as the operator's executor does, so the volumes stated here are recorded as theirs.
                record_operator_layer=True,
                iva_compensation_decision=report.decision,
                filing_period_date=date(2026, 6, 30),
                ports=_calculation_ports_97,
                clock=_FILING_WALLET_CAPTURED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:iva-wallet-engine-filing", operation=operation
                ),
            ).revision
        seed_clean_cross_period_sources(
            work_unit,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            filing_repository=filing_repo,
            bucket_event_repository=event_repo,
            operation=operation,
        )
        store_prior_303_compensation(CalculationObservationRepository(), amount=Decimal("1200"))
        with bundled_indexed_authority().operation() as operation:
            verification_report = verify_modelo_revision_with_preconditions(
                revision.calculation_revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                verification_repositories=build_test_verification_repository_bundle(),
                actor="operator",
                workflow_profile=workflow_profile(taxpayer_nif),
                settings=Settings(
                    cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
                    cadrumo_clave_movil_dni_nie=SecretStr(taxpayer_nif),
                ),
                clock=datetime(2026, 7, 15, 9, 0, 0, tzinfo=UTC),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report
        assert verification_report.granted_verificado_completo is True

        with bundled_indexed_authority().operation() as operation:
            filing = file_modelo_revision(
                revision.calculation_revision_id,
                approved_verification_report_id=verification_report.verification_report_id,
                actor="operator",
                workflow_profile=workflow_profile(taxpayer_nif),
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                ports=build_filing_action_ports(bucket_id=BUCKET_ID, operation=operation),
                settings=Settings(
                    cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
                    cadrumo_clave_movil_dni_nie=SecretStr(taxpayer_nif),
                ),
                clock=datetime(2026, 7, 15, 10, 0, 0, tzinfo=UTC),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).record

        assert filing.status is ModeloRecordStatus.VIGENTE
        assert filing.aeat_accepted is False
        assert filing.external_evidence is None
        stored_revision = calc_repo.load(operation=operation).get(revision.calculation_revision_id)
        assert stored_revision is not None
        assert stored_revision.state is CalculationRevisionState.PRESENTADO
        stored_work_unit = work_repo.load().get(work_unit.work_unit_id)
        assert stored_work_unit is not None
        assert stored_work_unit.filed_calculation_revision_id == revision.calculation_revision_id
        assert (
            filing_repo.load(operation=operation).current_for(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=TARGET_YEAR,
                period=period(TARGET_YEAR, TARGET_PERIOD),
            )
            == filing
        )


def _calculate_verify_and_file_303_with_wallet_credit(
    snapshot,
    *,
    taxpayer_nif: str,
    wallet_pending: Decimal,
    seed_clean_sources: bool,
    verification_time: datetime,
    filing_time: datetime,
    work_unit,
    work_repo,
    calc_repo,
    event_repo,
    filing_repo,
    operation: PinnedAuthorityOperation,
):
    """Calculate, verify and locally file one 303 against a stored wallet credit."""
    store_prior_303_compensation(CalculationObservationRepository(), amount=wallet_pending)
    with bundled_indexed_authority().operation() as operation:
        report = reconcile_modelo_303_iva_compensation(
            snapshot,
            taxpayer_nif=taxpayer_nif,
            wallet=wallet_observation(
                pending=wallet_pending, taxpayer_nif=taxpayer_nif, captured_at=_FILING_WALLET_CAPTURED_AT
            ),
            repository=CalculationObservationRepository(),
            decision_repository=IvaWalletDecisionRepository(operation=operation),
            decided_at=_FILING_WALLET_CAPTURED_AT,
            local_recurrence=None,
            prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
            operation=operation,
        )
    with calculation_ports_for_test(
        bucket_id=BUCKET_ID,
        work_unit_repository=work_repo,
        calculation_repository=calc_repo,
        bucket_event_repository=event_repo,
    ) as calculation_ports:
        seed_m303_period_cuotas(work_unit.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
        revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id,
            actor="operator",
            casilla_inputs={
                "iva.prorrata-volumen-con-derecho": Decimal("100.00"),
                "iva.prorrata-volumen-total": Decimal("100.00"),
            },
            binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
            # Calculated as the operator's executor does, so the volumes stated here are recorded as theirs.
            record_operator_layer=True,
            iva_compensation_decision=report.decision,
            filing_period_date=date(2026, 6, 30),
            ports=calculation_ports,
            clock=_FILING_WALLET_CAPTURED_AT,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period,
                reference="test:iva-wallet-engine-filing-supersession",
                operation=operation,
            ),
        ).revision
    if seed_clean_sources:
        seed_clean_cross_period_sources(
            work_unit,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            filing_repository=filing_repo,
            bucket_event_repository=event_repo,
            operation=operation,
        )
    store_prior_303_compensation(CalculationObservationRepository(), amount=wallet_pending)
    with bundled_indexed_authority().operation() as operation:
        verification = verify_modelo_revision_with_preconditions(
            revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="operator",
            workflow_profile=workflow_profile(taxpayer_nif),
            settings=Settings(
                cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
                cadrumo_clave_movil_dni_nie=SecretStr(taxpayer_nif),
            ),
            clock=verification_time,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report
    assert verification.granted_verificado_completo is True
    with bundled_indexed_authority().operation() as operation:
        filing = file_modelo_revision(
            revision.calculation_revision_id,
            approved_verification_report_id=verification.verification_report_id,
            actor="operator",
            workflow_profile=workflow_profile(taxpayer_nif),
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            ports=build_filing_action_ports(bucket_id=BUCKET_ID, operation=operation),
            settings=Settings(
                cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
                cadrumo_clave_movil_dni_nie=SecretStr(taxpayer_nif),
            ),
            clock=filing_time,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).record
    return revision, filing


def _assert_refiling_settlements(
    *, first_filing, second_filing, revisions, filing_repo, calc_repo, filing_times, operation: PinnedAuthorityOperation
) -> None:
    first_snapshot = first_filing.settlement
    second_snapshot = second_filing.settlement
    assert first_snapshot is not None
    assert second_snapshot is not None
    assert first_filing.aeat_accepted is False
    assert second_filing.aeat_accepted is False

    catalogue = filing_repo.load(operation=operation)
    retired = catalogue.get(first_filing.filing_record_id)
    current = catalogue.current_for(
        bucket_id=BUCKET_ID,
        modelo="303",
        filing_year=TARGET_YEAR,
        period=period(TARGET_YEAR, TARGET_PERIOD),
    )
    assert isinstance(retired, ModeloRecord)
    assert retired.status is ModeloRecordStatus.SUPERSEDIDO
    assert retired.superseded_at == filing_times[1]
    assert retired.superseded_by_filing_record_id == second_filing.filing_record_id
    assert isinstance(retired.settlement, IvaSettlementSnapshot)
    assert retired.settlement == first_snapshot
    assert retired.settlement.calculation_revision_id == revisions[0].calculation_revision_id
    assert retired.settlement.credit_snapshot.opening_amount == Decimal("1200.00")
    assert retired.settlement.credit_snapshot.generated_amount == Decimal("0")
    assert retired.settlement.credit_snapshot.applied_amount == Decimal("1000.00")
    assert retired.settlement.credit_snapshot.remaining_amount == Decimal("200.00")

    assert isinstance(current, ModeloRecord)
    assert current == second_filing
    assert isinstance(current.settlement, IvaSettlementSnapshot)
    assert current.settlement == second_snapshot
    assert current.settlement.calculation_revision_id == revisions[1].calculation_revision_id
    assert current.settlement.credit_snapshot.opening_amount == Decimal("600.00")
    assert current.settlement.credit_snapshot.generated_amount == Decimal("0")
    assert current.settlement.credit_snapshot.applied_amount == Decimal("600.00")
    assert current.settlement.credit_snapshot.remaining_amount == Decimal("0")
    assert current.settlement != retired.settlement
    calculations = calc_repo.load(operation=operation)
    superseded_revision = calculations.get(revisions[0].calculation_revision_id)
    presented_revision = calculations.get(revisions[1].calculation_revision_id)
    assert superseded_revision is not None
    assert superseded_revision.state is CalculationRevisionState.PRESENTADO_SUPERSEDIDO
    assert presented_revision is not None
    assert presented_revision.state is CalculationRevisionState.PRESENTADO


def test_refiling_local_modelo_303_preserves_each_settlement_credit_snapshot_and_lifecycle(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A replacement local 303 keeps the retired filing's settlement evidence.

    Local filing is deliberately not an AEAT confirmation.  Each replacement
    retains the original 303's filing-time credit snapshot for audit, while
    only the current record exposes the replacement snapshot.
    """
    taxpayer_nif = "X0001500M"
    verification_times = (
        datetime(2026, 7, 15, 9, 0, 0, tzinfo=UTC),
        datetime(2026, 7, 16, 9, 0, 0, tzinfo=UTC),
    )
    filing_times = (
        datetime(2026, 7, 15, 10, 0, 0, tzinfo=UTC),
        datetime(2026, 7, 16, 10, 0, 0, tzinfo=UTC),
    )
    with frozen_clock(_FILING_WALLET_CAPTURED_AT), secure_backend(tmp_path):
        store_operator_profile_with_tax_id(taxpayer_nif)
        snapshot = snapshot_303()
        work_unit, work_repo, calc_repo, event_repo = work_unit_repositories_with_modelo_303_work_unit(
            snapshot, operation=operation
        )
        filing_repo = ModeloRecordCatalogueRepository()
        revisions = []
        filings = []

        for index, wallet_pending in enumerate((Decimal("1200.00"), Decimal("600.00"))):
            revision, filing = _calculate_verify_and_file_303_with_wallet_credit(
                snapshot,
                taxpayer_nif=taxpayer_nif,
                wallet_pending=wallet_pending,
                seed_clean_sources=index == 0,
                verification_time=verification_times[index],
                filing_time=filing_times[index],
                work_unit=work_unit,
                work_repo=work_repo,
                calc_repo=calc_repo,
                event_repo=event_repo,
                filing_repo=filing_repo,
                operation=operation,
            )
            revisions.append(revision)
            filings.append(filing)

        first_filing, second_filing = filings
        _assert_refiling_settlements(
            first_filing=first_filing,
            second_filing=second_filing,
            revisions=revisions,
            filing_repo=filing_repo,
            calc_repo=calc_repo,
            filing_times=filing_times,
            operation=operation,
        )


def test_local_filed_303_compensation_updates_wallet_balance_but_next_period_still_requires_authority(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    taxpayer_nif = "X0001500M"
    filed_period = period(TARGET_YEAR, "1T")
    decided_1t_at = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)
    filing_profile = workflow_profile(taxpayer_nif).model_copy(
        update={"activity_start_date": date(2026, 1, 1)},
    )
    with frozen_clock(DECIDED_AT), secure_backend(tmp_path):
        store_operator_profile_with_tax_id(taxpayer_nif)
        snapshot_1t = snapshot_303(period="1T")
        with bundled_indexed_authority().operation() as operation:
            report_1t = reconcile_modelo_303_iva_compensation(
                snapshot_1t,
                taxpayer_nif=taxpayer_nif,
                wallet=None,
                repository=CalculationObservationRepository(),
                decision_repository=IvaWalletDecisionRepository(operation=operation),
                decided_at=decided_1t_at,
                treat_absent_recurrence_as_first_period=True,
                local_recurrence=None,
                prefill_report=BindingPrefillReport(prefilled=(), binding_values={}),
                operation=operation,
            )
        assert report_1t.decision.divergence == "first_period_zero"

        work_repo, calc_repo, event_repo = work_unit_repositories()
        ModeloRecordCatalogueRepository()
        work_unit_1t = create_modelo_303_work_unit(
            snapshot_1t,
            work_unit_repository=work_repo,
            clock=decided_1t_at,
            operation=operation,
        )
        with calculation_ports_for_test(
            bucket_id=BUCKET_ID,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as _calculation_ports_210:
            seed_m303_period_cuotas(work_unit_1t.work_unit_id, soportado=M303_LEDGER_CUOTA, operation=operation)
            revision_1t = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_1t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=report_1t.decision,
                filing_period_date=date(2026, 3, 31),
                ports=_calculation_ports_210,
                clock=decided_1t_at,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_1t.period, reference="test:iva-wallet-engine-filing", operation=operation
                ),
            ).revision
        assert revision_1t.casilla_values[M303_RESULTADO_CASILLA] < Decimal("0")
        generated_carry = revision_1t.casilla_values[M303_DISPONIBLE_CASILLA]
        assert generated_carry > Decimal("0")

        with bundled_indexed_authority().operation() as operation:
            verification = verify_modelo_revision_with_preconditions(
                revision_1t.calculation_revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                verification_repositories=build_test_verification_repository_bundle(),
                actor="operator",
                workflow_profile=filing_profile,
                settings=Settings(
                    cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
                    cadrumo_clave_movil_dni_nie=SecretStr(taxpayer_nif),
                ),
                clock=datetime(2026, 4, 15, 9, 0, 0, tzinfo=UTC),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report
        assert verification.granted_verificado_completo is True

        with bundled_indexed_authority().operation() as operation:
            filing = file_modelo_revision(
                revision_1t.calculation_revision_id,
                approved_verification_report_id=verification.verification_report_id,
                actor="operator",
                workflow_profile=filing_profile,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                ports=build_filing_action_ports(bucket_id=BUCKET_ID, operation=operation),
                settings=Settings(
                    cadrumo_auth_provider=AuthProviderKind.CLAVE_MOVIL,
                    cadrumo_clave_movil_dni_nie=SecretStr(taxpayer_nif),
                ),
                clock=datetime(2026, 4, 15, 10, 0, 0, tzinfo=UTC),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).record
        assert filing.status is ModeloRecordStatus.VIGENTE

        history = IvaCompensationHistoryRepository().load_period(filed_period, operation=operation)
        assert history is not None
        assert history.taxpayer_nif == taxpayer_nif
        assert history.provenance is IvaCompensationStateProvenance.APP_FILING
        assert history.generated_amount == generated_carry
        assert history.available_end_amount == generated_carry
        assert filing.settlement is not None
        assert filing.settlement.declared_liability == Decimal("0")
        assert filing.settlement.credit_snapshot.opening_amount == history.prior_pending_amount
        assert filing.settlement.credit_snapshot.generated_amount == history.generated_amount
        assert filing.settlement.credit_snapshot.applied_amount == history.applied_amount
        assert filing.settlement.credit_snapshot.remaining_amount == history.available_end_amount
        assert filing.settlement.refund_election_intent is False
        assert filing.settlement.refund_state is IvaSettlementRefundState.NOT_REQUESTED
        balance = query_iva_wallet_balance(
            as_of_year=2026,
            repository=IvaCompensationHistoryRepository(),
            operation=operation,
        )
        assert balance.total_balance == generated_carry
        assert balance.lot_count == 1

        snapshot_2t = snapshot_303()
        work_unit_2t = create_modelo_303_work_unit(snapshot_2t, work_unit_repository=work_repo, operation=operation)
        with (
            pytest.raises(ModeloIvaWalletReconciliationBlockedError) as exc_info,
            calculation_ports_for_test(
                bucket_id=BUCKET_ID,
                work_unit_repository=work_repo,
                calculation_repository=calc_repo,
                bucket_event_repository=event_repo,
            ) as _calculation_ports_279,
        ):
            seed_m303_period_cuotas(work_unit_2t.work_unit_id, repercutido=M303_LEDGER_CUOTA, operation=operation)
            calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit_2t.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values=modelo_303_engine_inputs(),
                iva_compensation_decision=None,
                filing_period_date=date(2026, 6, 30),
                ports=_calculation_ports_279,
                clock=DECIDED_AT,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit_2t.period, reference="test:iva-wallet-engine-filing", operation=operation
                ),
            )

        assert (
            exc_info.value.translated_message
            == "application.iva_wallet.decision_reason.local_recurrence_requires_override"
        )
        assert exc_info.value.context is not None
        assert exc_info.value.context["divergence"] == "wallet_missing"
        # The refusal's door is the override of 2T's carry, prefilled with the
        # amount the locally filed 1T left available.
        verdict = exc_info.value.precondition_failure.verdict
        assert verdict.action is not None
        assert verdict.action.action_id == "operator.modelo.iva_wallet.override"
        bound = {item.argument_name: item.value for item in verdict.argument_bindings if item.value is not None}
        assert bound == {
            "filing_year": work_unit_2t.period.filing_year,
            "period": work_unit_2t.period.registry_token,
            "amount": history.available_end_amount,
        }
        assert set(verdict.missing_argument_names) == {"reason", "evidence_locator"}
