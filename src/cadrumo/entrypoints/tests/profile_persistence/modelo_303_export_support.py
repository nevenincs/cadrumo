"""Shared Modelo 303 export builders for wallet and output-path tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from cadrumo.entrypoints.tests.profile_persistence.registered_calculate_support import calculate_as_filer_enters
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.justificante_metadata import persist_justificante_metadata
from ....adapters.persistence.profile.tests.modelo_303_filed_disposition import modelo_303_filed_disposition
from ....adapters.persistence.profile.tests.modelo_export_support import (
    seed_profile,
    synthetic_valid_nif,
)
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.storage.operator_scope import build_operator_scope_ports
from ....adapters.persistence.storage.runtime import inspect_bucket_storage_runtime
from ....adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ....application.calculations.cross_period_clean_state import cross_period_dependency_requirements
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....core.config import Settings
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.bindings import CasillaObservation, RegistryModeloObservation
from ....domain.calculations.registry.casilla_membership import casillas_by_id
from ....domain.calculations.registry.ids import BindingId
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ....domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)
from ....domain.modelos.calculation_repository import upsert_calculation_revision
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.filing_record import (
    AeatConfirmationState,
    ExternalEvidence,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordStatus,
    derive_filing_record_id,
)
from ....domain.modelos.filing_repository import upsert_filing_record
from ....domain.modelos.repository import upsert_work_unit
from ....domain.modelos.verification_report import VerificationReport
from ....tests.env_scope import ready_clave_settings
from .file_flow_test_support import calculation_ports_for_test
from .m303_annual_ledger_support import M303_LEDGER_CUOTA, seed_m303_period_cuotas

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()
#: The quarterly Modelo 303 schedule needs the gran empresa condition (LIVA
#: art. 121, RIVA art. 71) stated; these synthetic filers state it as a no.
QUARTERLY_303_FILER_FACTS: dict[str, str] = {"censo.large_company": "false"}
#: When the verified 2T revision's verification runs; a replay of the export
#: freezes its clock just after it, so the captured wallet stays fresh.
M303_SUPPORT_VERIFIED_AT = datetime(2026, 5, 21, 12, 2, tzinfo=UTC)


def external_filing_observations(*, casilla_values, snapshot):
    """Build grounded observations for the imported baseline fixture.

    This is test-fixture composition: the registry remains the authority for
    legal/source references, while the adapter tests construct the persisted
    external baseline without reaching into a private application helper.
    """
    definitions = casillas_by_id(snapshot.revision)
    observations = []
    for casilla_id, value in casilla_values.items():
        definition = definitions.get(casilla_id)
        if definition is None:
            raise ValueError(f"fixture casilla {casilla_id!r} is absent from the registry snapshot")
        observations.append(
            CasillaObservation(
                casilla_id=casilla_id,
                value=value,
                formula_id=None,
                operand_refs=(),
                operand_casilla_refs=(),
                operand_values=(),
                legal_refs=definition.legal_refs,
                source_refs=definition.source_refs,
            )
        )
    return tuple(observations)


def _m303_snapshot_ref(period: str) -> RegistrySnapshotRef:
    return published_authority_operation().snapshot("303", filing_year=2026, period=period).snapshot_ref


def blocked_wallet_decision(*, taxpayer_nif: str, period: str = "2T") -> IvaCompensationReconciliationDecision:
    now = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
    source_ref = _m303_snapshot_ref("1T")
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=taxpayer_nif,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, period),
        target_registry_snapshot_ref=_m303_snapshot_ref(period),
        source_registry_snapshot_refs=(source_ref,),
        selected_authority="missing",
        selected_amount=None,
        wallet_amount=Decimal("1200.00"),
        local_recurrence_amount=Decimal("800.00"),
        override_amount=None,
        divergence="wallet_higher",
        blocked=True,
        stale_wallet=False,
        reason_identity="wallet_local_recurrence_divergence",
        wallet_captured_at=now,
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="aeat_wallet",
                amount=Decimal("1200.00"),
                source_locator="aeat-wallet:synthetic-modelo-303-export-divergence",
                captured_at=now,
                registry_snapshot_refs=(),
            ),
            IvaCompensationAuthoritySource(
                source_kind="local_recurrence",
                amount=Decimal("800.00"),
                source_locator="observation-envelope:303:2026:1T",
                source_modelo="303",
                source_filing_year=2026,
                source_periods=(Period.from_year_and_code(2026, "1T"),),
                registry_snapshot_refs=(source_ref,),
            ),
        ),
        decided_at=now,
    )


def filed_history_only_wallet_decision(
    *,
    taxpayer_nif: str,
    period: str = "2T",
) -> IvaCompensationReconciliationDecision:
    now = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
    source_ref = _m303_snapshot_ref("1T")
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=taxpayer_nif,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, period),
        target_registry_snapshot_ref=_m303_snapshot_ref(period),
        source_registry_snapshot_refs=(source_ref,),
        selected_authority="filed_history",
        selected_amount=Decimal("800.00"),
        wallet_amount=None,
        local_recurrence_amount=Decimal("800.00"),
        override_amount=None,
        divergence="filed_history_only",
        blocked=True,
        stale_wallet=False,
        reason_identity="filed_history_requires_override",
        wallet_captured_at=None,
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="filed_history_observation",
                amount=Decimal("800.00"),
                source_locator="observation-envelope:303:2026:1T",
                source_modelo="303",
                source_filing_year=2026,
                source_periods=(Period.from_year_and_code(2026, "1T"),),
                registry_snapshot_refs=(source_ref,),
            ),
        ),
        decided_at=now,
    )


def _wallet_only_decision(*, taxpayer_nif: str, period: str = "2T") -> IvaCompensationReconciliationDecision:
    now = datetime(2026, 5, 19, 12, 0, 0, tzinfo=UTC)
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=taxpayer_nif,
        target_year=2026,
        target_period=Period.from_year_and_code(2026, period),
        target_registry_snapshot_ref=_m303_snapshot_ref(period),
        source_registry_snapshot_refs=(),
        selected_authority="aeat_wallet",
        selected_amount=Decimal("1200.00"),
        wallet_amount=Decimal("1200.00"),
        local_recurrence_amount=None,
        override_amount=None,
        divergence="wallet_only",
        blocked=False,
        stale_wallet=False,
        reason_identity="aeat_wallet_uncrosschecked",
        wallet_captured_at=now,
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="aeat_wallet",
                amount=Decimal("1200.00"),
                source_locator="aeat-wallet:synthetic-modelo-303-export-wallet-only",
                captured_at=now,
                registry_snapshot_refs=(),
            ),
        ),
        decided_at=now,
    )


def _modelo_303_engine_inputs() -> dict[BindingId, Decimal]:
    """The operator-owned binding a Modelo 303 calculation takes; the cuotas come from the ledger."""
    return {"modelo-303-profile-state-attribution-ratio": Decimal("100")}


#: Manual, formula-operand "resultado" casillas the fichero-BOE completeness
#: manifest requires but that the engine never auto-zero-fills (unlike a
#: ledger-bound or computed casilla, an unset manual input is simply absent
#: from ``casilla_values``, not defaulted). Each feeds the casilla-71
#: ``modelo-303-iva-resultado-final`` formula (or a sibling "resultado"
#: identity) as an optional operand; the standard first-filing case is
#: "[70]=0 and [109]=0" per the registry formula comment, so a synthetic
#: fixture supplies explicit zeros to keep the draft representable-and-
#: rendered per the fichero-BOE parity gate
#: (``modelo-export-mirrors-official-structure``) rather than silently
#: omitting them.
MODELO_303_MANUAL_RESULTADO_CASILLA_ZEROS: dict[str, Decimal] = {
    "18": Decimal("0.00"),
    "58": Decimal("0.00"),
    "68": Decimal("0.00"),
    "70": Decimal("0.00"),
    "76": Decimal("0.00"),
    "77": Decimal("0.00"),
    "109": Decimal("0.00"),
}


def seed_modelo_303_1t_clean_state(
    *,
    bucket_id: str,
    taxpayer_tax_id: str,
    available_compensation: Decimal = Decimal("800.00"),
    work_unit_repository: WorkUnitCatalogueRepository | None = None,
    calculation_repository: CalculationRevisionCatalogueRepository | None = None,
    bucket_event_repository: BucketEventHistoryRepository | None = None,
    operation: PinnedAuthorityOperation,
) -> None:
    # The verb this fixture replaced defaulted its own repositories; the direct
    # writes below need concrete ones, so resolve the same bucket-local defaults.
    work_unit_repository = work_unit_repository or WorkUnitCatalogueRepository()
    calculation_repository = calculation_repository or CalculationRevisionCatalogueRepository()
    if bucket_event_repository is None:
        bucket_event_repository = BucketEventHistoryRepository(
            objects=secure_object_repository_for_bucket(bucket_id),
        )
    snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="2T")
    source_casilla_ids = sorted(
        {
            casilla_id
            for requirement in cross_period_dependency_requirements(snapshot)
            if requirement.source_modelo == "303"
            and requirement.filing_year == 2026
            and requirement.period == Period.from_year_and_code(2026, "1T")
            for casilla_id in requirement.source_casilla_ids
        },
    )
    assert source_casilla_ids, "Modelo 303 2T fixture must declare a 1T filed-history dependency"
    values = {casilla_id: Decimal(index + 1) for index, casilla_id in enumerate(source_casilla_ids)}
    values["iva.compensacion-disponible-fin-periodo"] = available_compensation
    values, source_headers = modelo_303_filed_disposition(
        values,
        source_locator="modelo-303-2026-1T:declaration-type",
    )
    source_snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="1T")
    persist_justificante_metadata(
        "JUST30320261T",
        modelo="303",
        filing_year=2026,
        period="1T",
        captured_at=datetime(2026, 5, 21, 11, 0, tzinfo=UTC),
        tax_id=taxpayer_tax_id,
    )
    work_unit = create_work_unit(
        bucket_id=bucket_id,
        modelo="303",
        filing_year=2026,
        period=Period.from_year_and_code(2026, "1T"),
        revision_id=source_snapshot.revision.id,
        ports=WorkLifecyclePorts(
            work_unit_repository=work_unit_repository, bucket_event_repository=bucket_event_repository
        ),
        clock=datetime(2026, 5, 21, 11, 0, tzinfo=UTC),
        operation=operation,
    )
    # Prior-1T filed history is a PRECONDITION of these wallet-gate tests, not
    # their subject, so the fixture authors the end state directly. Modelo 303
    # external import is refused outright (it cannot infer the typed
    # filing-instance evidence a 303 filing requires), so routing through
    # ``import_external_filing_evidence`` is no longer available here. The
    # persisted shape below mirrors exactly what that verb used to leave behind:
    # a PRESENTADO revision, a VIGENTE ModeloRecord carrying the justificante
    # reference, and the advanced work-unit pointers.
    filed_at = datetime(2026, 5, 21, 11, 1, tzinfo=UTC)
    filed_by = "aeat-import-test"
    # This revision represents imported AEAT evidence. The validated observation
    # envelope below independently grounds the prior-period carry, so its amount
    # must agree with the wallet whenever the fixture expects verification.
    prior_filing_instance_evidence = None
    prior_observations = external_filing_observations(
        casilla_values=values,
        snapshot=source_snapshot,
    )
    prior_revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values=values,
        filing_instance_evidence=prior_filing_instance_evidence,
        source_provenance=(),
    )
    prior_revision = CalculationRevision(
        calculation_revision_id=prior_revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.PRESENTADO,
        casilla_values=values,
        observations=prior_observations,
        created_at=filed_at,
        updated_at=filed_at,
        verified_at=filed_at,
        verified_by=filed_by,
        filed_at=filed_at,
        filed_by=filed_by,
        filing_instance_evidence=prior_filing_instance_evidence,
        source_provenance=(),
    )
    calculation_repository.save(
        upsert_calculation_revision(
            calculation_repository.load(operation=operation), prior_revision, authority=operation
        ),
        operation=operation,
    )
    prior_filing_record_id = derive_filing_record_id(
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=prior_revision_id,
        filed_by=filed_by,
    )
    filing_repository = ModeloRecordCatalogueRepository()
    filing_repository.save(
        upsert_filing_record(
            filing_repository.load(operation=operation),
            ModeloRecord(
                filing_record_id=prior_filing_record_id,
                work_unit_id=work_unit.work_unit_id,
                calculation_revision_id=prior_revision_id,
                bucket_id=work_unit.bucket_id,
                modelo=work_unit.modelo,
                filing_year=work_unit.filing_year,
                period=work_unit.period,
                filed_at=filed_at,
                filed_by=filed_by,
                notes=None,
                origin=FilingOrigin.AEAT,
                confirmation=AeatConfirmationState.CONFIRMADA,
                declaration_kind=FilingDeclarationKind.ORIGINAL,
                status=ModeloRecordStatus.VIGENTE,
                external_evidence=ExternalEvidence(
                    kind=ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
                    reference_id="JUST30320261T",
                    imported_at=filed_at,
                ),
            ),
        ),
        operation=operation,
    )
    work_unit_repository.save(
        upsert_work_unit(
            work_unit_repository.load(),
            work_unit.model_copy(
                update={
                    "current_calculation_revision_id": prior_revision_id,
                    "filed_calculation_revision_id": prior_revision_id,
                    "current_filing_record_id": prior_filing_record_id,
                    "updated_at": filed_at,
                },
            ),
        ),
    )
    CalculationObservationRepository().save(
        CalculationObservationRepository().prepare_observation_envelope(
            RegistryModeloObservation(
                modelo="303",
                filing_year=2026,
                period="1T",
                observations=registry_grounded_observations(
                    modelo="303",
                    filing_year=2026,
                    period="1T",
                    casilla_values=values,
                ),
            ),
            source_kind="aeat_sede_justificante",
            captured_at=datetime(2026, 5, 21, 11, 2, tzinfo=UTC),
            source_headers=source_headers,
            stamped_revision_id=source_snapshot.revision.id,
            source_metadata={
                "aeat_register_status": "ALTA",
                "aeat_expediente_id": "EXP-303-2026-1T",
                "aeat_justificante_csv": "JUST30320261T",
                "authenticated_identity": taxpayer_tax_id,
            },
            operation=operation,
        )
    )


def _wallet_decision_repository_at(sidecar_root: Path) -> tuple[IvaWalletDecisionRepository, Settings]:
    settings = Settings(cadrumo_storage_root=sidecar_root, cadrumo_active_profile="operator")
    objects = inspect_bucket_storage_runtime("operator", settings).secure_object_repository()
    with bundled_indexed_authority().operation() as operation:
        return IvaWalletDecisionRepository(objects=objects, operation=operation), settings


def calculate_and_verify_modelo_303_revision(
    *,
    positive_result: bool = False,
    negative_result: bool = False,
    casilla_111: Decimal | None = None,
    autoconsumo_promotor_base: Decimal | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[
    str,
    str,
    VerificationReport,
    CalculationRevision,
    WorkUnitCatalogueRepository,
    CalculationRevisionCatalogueRepository,
    BucketEventHistoryRepository,
]:
    """Calculate one 2026 2T Modelo 303 revision and run the real verify gate over it.

    The report is returned whatever it grants, so a caller can assert a refusal;
    the revision is reloaded after verification so it carries the state the
    gate left it in.
    """
    taxpayer_nif = synthetic_valid_nif(12_345_678, authority=operation)
    bucket_id = seed_profile(
        tax_id=taxpayer_nif,
        profile_overrides={"identity.surnames": "Test Surnames", **QUARTERLY_303_FILER_FACTS},
    )
    snapshot = published_authority_operation().snapshot("303", filing_year=2026, period="2T")
    work_repo = WorkUnitCatalogueRepository()
    calc_repo = CalculationRevisionCatalogueRepository()
    event_repo = BucketEventHistoryRepository()
    decision = _wallet_only_decision(taxpayer_nif=taxpayer_nif)
    IvaWalletDecisionRepository(operation=operation).save_decision(decision)

    work_unit = create_work_unit(
        bucket_id=bucket_id,
        modelo="303",
        filing_year=2026,
        period=Period.from_year_and_code(2026, "2T"),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=work_repo, bucket_event_repository=event_repo),
        clock=datetime(2026, 5, 21, 12, 0, tzinfo=UTC),
        operation=operation,
    )
    binding_values = _modelo_303_engine_inputs()
    # The quarter's cuotas are ledger rows. The wallet-only decision applies
    # EUR 1,200 of prior compensation; a positive result deliberately exceeds
    # that carry so public payment-election paths see a genuinely positive M303.
    seed_m303_period_cuotas(
        work_unit.work_unit_id,
        repercutido=Decimal("2400.00") if positive_result else M303_LEDGER_CUOTA,
        soportado=Decimal("2000.00") if negative_result else Decimal("0.00"),
        operation=operation,
    )
    if autoconsumo_promotor_base is not None:
        binding_values["modelo-303-autoconsumo-promotor-base"] = autoconsumo_promotor_base

    casilla_inputs = {
        "iva.prorrata-volumen-con-derecho": Decimal("100.00"),
        "iva.prorrata-volumen-total": Decimal("100.00"),
        **MODELO_303_MANUAL_RESULTADO_CASILLA_ZEROS,
    }
    if casilla_111 is not None:
        casilla_inputs["111"] = casilla_111
    with calculation_ports_for_test(
        bucket_id=bucket_id,
        work_unit_repository=work_repo,
        calculation_repository=calc_repo,
        bucket_event_repository=event_repo,
    ) as _calculation_ports_481:
        revision = calculate_as_filer_enters(
            work_unit.work_unit_id,
            actor="operator",
            casilla_inputs=casilla_inputs,
            binding_values=binding_values,
            iva_compensation_decision=decision,
            filing_instance_evidence=general_m303_filing_evidence(
                work_unit.period,
                reference="test:export-modelo-303-support",
                operation=operation,
            ),
            filing_period_date=date(2026, 6, 30),
            ports=_calculation_ports_481,
            clock=datetime(2026, 5, 21, 12, 1, tzinfo=UTC),
        ).revision
    seed_modelo_303_1t_clean_state(
        bucket_id=bucket_id,
        taxpayer_tax_id=taxpayer_nif,
        available_compensation=Decimal("1200.00"),
        work_unit_repository=work_repo,
        calculation_repository=calc_repo,
        bucket_event_repository=event_repo,
        operation=operation,
    )
    with bundled_indexed_authority().operation() as operation:
        report = verify_modelo_revision_with_preconditions(
            revision.calculation_revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=build_test_verification_repository_bundle(),
            actor="operator",
            workflow_profile=TaxpayerProfile(tax_id=taxpayer_nif, iva_regime=IVARegime("GENERAL")),
            settings=ready_clave_settings(taxpayer_nif),
            clock=M303_SUPPORT_VERIFIED_AT,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report
    verified = calc_repo.load(operation=operation).revisions[revision.calculation_revision_id]
    return taxpayer_nif, bucket_id, report, verified, work_repo, calc_repo, event_repo


def build_verified_modelo_303_revision(
    *,
    positive_result: bool = False,
    negative_result: bool = False,
    casilla_111: Decimal | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[
    str,
    str,
    CalculationRevision,
    WorkUnitCatalogueRepository,
    CalculationRevisionCatalogueRepository,
    BucketEventHistoryRepository,
]:
    taxpayer_nif, bucket_id, report, verified, work_repo, calc_repo, event_repo = (
        calculate_and_verify_modelo_303_revision(
            positive_result=positive_result,
            negative_result=negative_result,
            casilla_111=casilla_111,
            operation=operation,
        )
    )
    assert report.granted_verificado_completo is True, report.model_dump_json(indent=2)
    return taxpayer_nif, bucket_id, verified, work_repo, calc_repo, event_repo
