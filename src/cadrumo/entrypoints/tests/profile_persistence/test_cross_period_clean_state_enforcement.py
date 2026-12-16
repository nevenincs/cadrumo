"""Filing-grade Modelo gates for cross-period clean-state proof."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.modelo_303_filed_disposition import modelo_303_filed_disposition
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.retencion_soportada_seed import seed_payer_certificate
from ....adapters.persistence.storage.operator_scope import build_operator_scope_ports
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....application.tests.wizard_catalogue_fixtures import register_wizard_catalogue
from ....domain.calculations.registry.tests.registry_observations import revision_id_for_observation
from ....domain.user_profile.values import create_user_profile_record

__all__ = ["register_wizard_catalogue"]

from ....adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from ....adapters.persistence.profile.tests.justificante_metadata import persist_justificante_metadata
from ....adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from ....adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.calculations.cross_period_clean_state import cross_period_dependency_requirements
from ....application.calculations.cross_period_models import (
    CrossPeriodExpectedMemberSet,
    NoPriorObligationProvenanceKind,
)
from ....application.calculations.observations_repository import (
    APP_FILING_SOURCE_KIND,
    ObservationSourceKind,
    is_official_aeat_observation_source,
)
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.modelo.action_errors import ModeloCrossPeriodCleanStateError
from ....application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.calculation_screen import calculation_screen_stamp
from ....application.modelo.export import export_modelo_revision
from ....application.modelo.export_contracts import ModeloExportCommand
from ....application.modelo.external_import_actions import import_external_filing_evidence
from ....application.modelo.filing_actions import file_modelo_revision
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.work_lifecycle import create_work_unit
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....core.retencion_soportada import RetencionSoportadaClase
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.bindings import RegistryModeloObservation
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from ....domain.contribuyente.entity_type import EntityType
from ....domain.deadlines.models import (
    CrossPeriodGroupMemberRoster,
    IrpfIncomeCategory,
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
from ....domain.modelos.verification_report import (
    ModeloVerificationFindingKind,
    VerificationCompletenessStatus,
    VerificationReport,
    derive_verification_report_id,
)
from ....domain.modelos.verification_repository import upsert_verification_report
from ....domain.modelos.work_unit import WorkUnit
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact
from ....tests.env_scope import ready_clave_settings
from ...adapter_composition_work_ports import build_calculation_action_ports, build_filing_action_ports
from .verification_substance_support import general_iva_workflow_profile
from .work_income_support import UNSTATED_WORK_INCOME_AS_ZERO

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
_CLOCK = datetime(2026, 6, 5, 10, 0, tzinfo=UTC)
# A monthly modelo 353 period whose presentation window is open at _CLOCK.
_GROUP_PERIOD = "05"
_M390_EJERCICIO_CASILLA: CasillaId = validated_casilla_id(
    "decl.ejercicio",
    surface="_M390_EJERCICIO_CASILLA",
)
_M390_TIPO_DECLARACION_CASILLA: CasillaId = validated_casilla_id(
    "decl.tipo-declaracion",
    surface="_M390_TIPO_DECLARACION_CASILLA",
)
_M202_2026_2P_REQUIRED_BINDING_OVERRIDES = {
    "modelo-202-cuota-base-ejercicio-anterior": "0",
    "modelo-202-incn-prior-12-months": "7000000",
    "modelo-202-pagos-fraccionados-anteriores": "0",
}
_CROSS_PERIOD_EXPORT_PROFILE_ID = "39000000-0000-4000-8000-000000000001"
_CROSS_PERIOD_FILE_PROFILE_ID = "39000000-0000-4000-8000-000000000002"
_CROSS_PERIOD_MARK_PROFILE_ID = "39000000-0000-4000-8000-000000000003"
_CROSS_PERIOD_303_PROFILE_ID = "30300000-0000-4000-8000-000000000303"
_SALARIED_M100_PROFILE_ID = "10000000-0000-4000-8000-000000000100"
_SALARIED_M100_ZERO_BIN_PROFILE_ID = "10000000-0000-4000-8000-000000000101"
_CROSS_PERIOD_390_IMPORTED_PROFILE_ID = "39000000-0000-4000-8000-000000000390"
_CROSS_PERIOD_353_PROFILE_ID = "35300000-0000-4000-8000-000000000353"
_CROSS_PERIOD_353_ROSTER_PROFILE_ID = "35300000-0000-4000-8000-000000000354"
_DECLARED_CROSS_PERIOD_PROFILE_IDS = {
    ("390", "0A"): "39000000-0000-4000-8000-000000000004",
    ("180", "0A"): "18000000-0000-4000-8000-000000000180",
    ("193", "0A"): "19300000-0000-4000-8000-000000000193",
    ("100", "0A"): "10000000-0000-4000-8000-000000000102",
    ("202", "2P"): "20200000-0000-4000-8000-000000000202",
}


def _seed_ready_profile(bucket_id: str, objects: SecureObjectRepository | None = None, *, modelo: str = "390") -> None:
    is_legal_entity = modelo in {"200", "202", "353"}
    facts = [
        UserProfileFact(path="identity.tax_id", value="B00015016" if is_legal_entity else "X0001500M"),
        UserProfileFact(path="identity.name", value="Test"),
        UserProfileFact(path="identity.surnames", value="Operator"),
        UserProfileFact(path="tax_residence.ccaa", value="madrid"),
        UserProfileFact(path="tax_residence.jurisdiction_scope", value="common_regime"),
        UserProfileFact(path="activities.description", value="economic activity"),
        UserProfileFact(path="iva.regime", value="GENERAL"),
        UserProfileFact(path="iva.m303_regime_composition", value="general"),
        UserProfileFact(path="iva.oss_enrolled", value=False),
        UserProfileFact(path="iva.redeme_enrolled", value=False),
        UserProfileFact(path="iva.cash_accounting_regime_enrolled", value=False),
        UserProfileFact(path="iva.voluntary_sii_enrolled", value=False),
        UserProfileFact(path="iva.hydrocarbon_deposit_advance_payment_deduction_entitled", value=False),
        # The taxpayer pays an employee and rent with retencion, so the payer modelos 111, 115, 180 and 190 apply.
        UserProfileFact(path="withholding.has_employees", value=True),
        UserProfileFact(path="withholding.pays_rent_with_retencion", value=True),
        # It also pays investment income with retencion, so Modelo 193 applies.
        UserProfileFact(path="withholding.pays_capital_income_with_retencion", value=True),
        # Stated, not defaulted: an unstated large-company condition selects
        # neither Modelo 303 cadence.
        UserProfileFact(path="censo.large_company", value=False),
        UserProfileFact(path="provenance.source", value="manual_cli"),
        UserProfileFact(path="censo.activity_start_date", value="2020-01-01"),
    ]
    if is_legal_entity:
        facts.extend(
            (
                UserProfileFact(path="identity.legal_name", value="Test Company SL"),
                UserProfileFact(path="taxpayer_type.entity_type", value="legal_entity"),
                UserProfileFact(path="taxpayer_type.legal_entity_form", value="sl"),
                UserProfileFact(path="taxpayer_type.incn_prior_12_months", value="7000000"),
                UserProfileFact(path="taxpayer_type.regimen_entidades_navieras_tonelaje", value=False),
            ),
        )
    else:
        facts.extend(
            (
                UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"),
                UserProfileFact(path="taxpayer_type.irpf_income_categories", value="actividad_economica"),
                UserProfileFact(path="irpf.estimation_regime", value="directa_normal"),
            ),
        )
    record = create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id=bucket_id,
        facts=tuple(facts),
        created_at=_CLOCK,
        updated_at=_CLOCK,
        context=profile_creation_context_for_test(),
    )
    seed_test_profile_record(record)


def _seed_m100_profile_facts(bucket_id: str, objects: SecureObjectRepository | None) -> None:
    record = create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id=bucket_id,
        facts=persona_facts_beneath(
            (
                UserProfileFact(path="identity.tax_id", value="X0001500M"),
                UserProfileFact(path="identity.name", value="Test"),
                UserProfileFact(path="identity.surnames", value="Salaried"),
                UserProfileFact(path="activities.description", value="salaried income"),
                UserProfileFact(path="provenance.source", value="manual_cli"),
                UserProfileFact(path="taxpayer_type.irpf_income_categories", value="trabajo"),
                UserProfileFact(path="renta_taxpayer.birth_date", value=date(1980, 3, 15)),
                UserProfileFact(path="renta_taxpayer.marital_status", value="1"),
                UserProfileFact(path="renta_taxpayer.sex", value="M"),
                UserProfileFact(path="renta_filing.declaration_type", value="1"),
                UserProfileFact(path="renta_family.descendants_eu_eea_deduction", value=False),
                UserProfileFact(path="renta_family.minor_children_in_unit", value=False),
            ),
            without=("irpf.estimation_regime", "censo.activity_start_date"),
        ),
        created_at=_CLOCK,
        updated_at=_CLOCK,
        context=profile_creation_context_for_test(),
    )
    seed_test_profile_record(record)


def _make_current_calculation(work_unit: WorkUnit, revision_id: str) -> None:
    """Point the work unit at the revision, as persisting a calculation does."""
    work_units = WorkUnitCatalogueRepository()
    work_units.save(
        upsert_work_unit(
            work_units.load(),
            work_unit.model_copy(update={"current_calculation_revision_id": revision_id, "updated_at": _CLOCK}),
        )
    )


def _seed_verified_revision(
    *,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: str,
    operation: PinnedAuthorityOperation,
) -> str:
    _seed_ready_profile(bucket_id, modelo=modelo)
    snapshot = published_authority_operation().snapshot(modelo, filing_year=filing_year, period=period)
    screen_stamp = calculation_screen_stamp(snapshot, operation=published_authority_operation())
    binding_overrides = _verified_revision_binding_overrides(
        modelo=modelo,
        filing_year=filing_year,
        period=period,
    )
    casilla_values = _verified_revision_casilla_values(
        modelo=modelo,
        filing_year=filing_year,
    )
    work_period = Period.from_year_and_code(filing_year, period)
    work_unit = create_work_unit(
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=work_period,
        revision_id=snapshot.revision.id,
        clock=_CLOCK,
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(),
            bucket_event_repository=BucketEventHistoryRepository(),
        ),
        operation=operation,
    )
    filing_instance_evidence = (
        general_m303_filing_evidence(work_period, reference="test:cross-period-clean-state:m303", operation=operation)
        if modelo == "303"
        else None
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides=binding_overrides,
        casilla_values=casilla_values,
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
        screen_stamp=screen_stamp,
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        binding_overrides=binding_overrides,
        casilla_values=casilla_values,
        observations=registry_grounded_observations(
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            casilla_values=casilla_values,
        ),
        created_at=_CLOCK,
        updated_at=_CLOCK,
        verified_at=_CLOCK,
        verified_by="operator-test",
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
        screen_stamp=screen_stamp,
    )
    repo = CalculationRevisionCatalogueRepository()
    repo.save(
        upsert_calculation_revision(repo.load(operation=operation), revision, authority=operation), operation=operation
    )
    _make_current_calculation(work_unit, revision_id)
    # These isolated filing-gate tests start from a synthetically verified
    # revision. Publish the matching prerequisite report explicitly; this
    # fixture does not assert that a verifier would grant this scenario.
    report_id = _fixture_report_id(revision_id)
    report_repo = VerificationReportCatalogueRepository()
    report_repo.save(
        upsert_verification_report(
            report_repo.load(),
            VerificationReport(
                verification_report_id=report_id,
                calculation_revision_id=revision_id,
                registry_snapshot_ref=revision.registry_snapshot_ref,
                completeness_status=VerificationCompletenessStatus.COMPLETE,
                findings=(),
                run_at=_CLOCK,
                verified_by="operator-test",
                granted_verificado_completo=True,
            ),
        )
    )
    return revision_id


def _fixture_report_id(revision_id: str) -> str:
    return derive_verification_report_id(
        calculation_revision_id=revision_id,
        completeness_status=VerificationCompletenessStatus.COMPLETE,
        findings=(),
        verified_by="operator-test",
    )


def _verified_revision_binding_overrides(
    *,
    modelo: str,
    filing_year: int,
    period: str,
) -> dict[str, str]:
    if modelo == "202" and filing_year == 2026 and period == "2P":
        return dict(_M202_2026_2P_REQUIRED_BINDING_OVERRIDES)
    return {}


def _verified_revision_casilla_values(*, modelo: str, filing_year: int) -> dict[CasillaId, Decimal]:
    if modelo == "390":
        return {
            _M390_EJERCICIO_CASILLA: Decimal(filing_year),
            _M390_TIPO_DECLARACION_CASILLA: Decimal("0"),
        }
    return {}


def _seed_draft_revision(
    *,
    bucket_id: str,
    modelo: str,
    filing_year: int,
    period: str,
    binding_overrides: dict[str, str] | None = None,
    relation_overrides: dict[str, str] | None = None,
    casilla_values: dict[CasillaId, Decimal] | None = None,
    operation: PinnedAuthorityOperation,
) -> str:
    _seed_ready_profile(bucket_id, modelo=modelo)
    snapshot = published_authority_operation().snapshot(modelo, filing_year=filing_year, period=period)
    screen_stamp = calculation_screen_stamp(snapshot, operation=published_authority_operation())
    work_period = Period.from_year_and_code(filing_year, period)
    work_unit = create_work_unit(
        bucket_id=bucket_id,
        modelo=modelo,
        filing_year=filing_year,
        period=work_period,
        revision_id=snapshot.revision.id,
        clock=_CLOCK,
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(),
            bucket_event_repository=BucketEventHistoryRepository(),
        ),
        operation=operation,
    )
    filing_instance_evidence = (
        general_m303_filing_evidence(work_period, reference="test:cross-period-clean-state:m303", operation=operation)
        if modelo == "303"
        else None
    )
    resolved_binding_overrides = binding_overrides or {}
    resolved_relation_overrides = relation_overrides or {}
    resolved_casilla_values = casilla_values or {}
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides=resolved_binding_overrides,
        relation_overrides=resolved_relation_overrides,
        casilla_values=resolved_casilla_values,
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
        screen_stamp=screen_stamp,
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.BORRADOR,
        binding_overrides=resolved_binding_overrides,
        relation_overrides=resolved_relation_overrides,
        casilla_values=resolved_casilla_values,
        created_at=_CLOCK,
        updated_at=_CLOCK,
        filing_instance_evidence=filing_instance_evidence,
        source_provenance=(),
        screen_stamp=screen_stamp,
    )
    repo = CalculationRevisionCatalogueRepository()
    repo.save(
        upsert_calculation_revision(repo.load(operation=operation), revision, authority=operation), operation=operation
    )
    _make_current_calculation(work_unit, revision_id)
    return revision_id


def test_export_refuses_verified_cross_period_revision_without_clean_sources(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_CROSS_PERIOD_EXPORT_PROFILE_ID) as profile:
        revision_id = _seed_verified_revision(
            bucket_id=profile.bucket_id,
            modelo="180",
            filing_year=2026,
            period="0A",
            operation=operation,
        )

        with (
            pytest.raises(ModeloCrossPeriodCleanStateError) as exc_info,
            bundled_indexed_authority().operation() as operation,
        ):
            export_modelo_revision(
                ModeloExportCommand(
                    calculation_revision_id=revision_id,
                    output_path=tmp_path / "modelo-180.txt",
                    actor="operator-test",
                ),
                workflow_profile=general_iva_workflow_profile(),
                export_ports=modelo_export_ports_for_test(
                    bucket_id=profile.bucket_id,
                    taxpayer_tax_id=general_iva_workflow_profile().tax_id,
                ),
                operation=operation,
                clock=_CLOCK,
            )

    assert exc_info.value.translated_message == "application.modelo.errors.cross_period_clean_state_incomplete"


def test_file_refuses_verified_cross_period_revision_without_clean_sources(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_CROSS_PERIOD_FILE_PROFILE_ID) as profile:
        revision_id = _seed_verified_revision(
            bucket_id=profile.bucket_id,
            modelo="390",
            filing_year=2025,
            period="0A",
            operation=operation,
        )

        with (
            pytest.raises(ModeloCrossPeriodCleanStateError) as exc_info,
            bundled_indexed_authority().operation() as operation,
        ):
            file_modelo_revision(
                revision_id,
                approved_verification_report_id=_fixture_report_id(revision_id),
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                ports=build_filing_action_ports(bucket_id=profile.bucket_id, operation=operation),
                actor="operator-test",
                workflow_profile=general_iva_workflow_profile(),
                operation=operation,
                clock=_CLOCK,
            )

    assert exc_info.value.translated_message == "application.modelo.errors.cross_period_clean_state_incomplete"


@pytest.mark.parametrize(
    ("modelo", "filing_year", "period"),
    (
        ("390", 2025, "0A"),
        ("180", 2026, "0A"),
        ("193", 2026, "0A"),
        ("100", 2025, "0A"),
        ("202", 2026, "2P"),
    ),
)
def test_file_refuses_declared_cross_period_modelos_without_clean_sources(
    tmp_path: Path, modelo: str, filing_year: int, period: str, *, operation: PinnedAuthorityOperation
) -> None:
    bucket_id = _DECLARED_CROSS_PERIOD_PROFILE_IDS[(modelo, period)]
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id) as profile:
        revision_id = _seed_verified_revision(
            bucket_id=profile.bucket_id,
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            operation=operation,
        )

        with (
            pytest.raises(ModeloCrossPeriodCleanStateError) as exc_info,
            bundled_indexed_authority().operation() as operation,
        ):
            file_modelo_revision(
                revision_id,
                approved_verification_report_id=_fixture_report_id(revision_id),
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                ports=build_filing_action_ports(bucket_id=profile.bucket_id, operation=operation),
                actor="operator-test",
                workflow_profile=general_iva_workflow_profile(),
                operation=operation,
                clock=_CLOCK,
            )

    assert exc_info.value.translated_message == "application.modelo.errors.cross_period_clean_state_incomplete"


def test_verify_modelo_303_reports_clean_state_blocker_for_carry_forward_dependency(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_CROSS_PERIOD_303_PROFILE_ID) as profile:
        revision_id = _seed_draft_revision(
            bucket_id=profile.bucket_id,
            modelo="303",
            filing_year=2026,
            period="2T",
            operation=operation,
        )

        with bundled_indexed_authority().operation() as operation:
            report = verify_modelo_revision_with_preconditions(
                revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                verification_repositories=build_test_verification_repository_bundle(),
                actor="operator-test",
                workflow_profile=general_iva_workflow_profile(),
                settings=ready_clave_settings("X0001500M"),
                clock=_CLOCK,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report

    assert any(
        finding.kind is ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN
        and finding.message_facts.get("source_modelo") == "303"
        for finding in report.findings
    )


def test_verify_salaried_taxpayer_m100_has_no_cross_period_withholding_block(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """C3 end-to-end: a declared employee's Modelo 100 verify reports NO cross-period dependency block.

    The empty-profile [100, 2025, 0A] file case above raises ModeloCrossPeriodCleanStateError
    (130/131 fail-closed enforced). A profile declaring TRABAJO income (no actividad económica)
    scopes every withholding/pagos dependency (111/115/123/130/131/180/184/190/193) out as
    not-applicable, so the salaried filer's M100 carries no CROSS_PERIOD_DEPENDENCY_UNCLEAN finding.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_SALARIED_M100_PROFILE_ID) as profile:
        revision_id = _seed_draft_revision(
            bucket_id=profile.bucket_id,
            modelo="100",
            filing_year=2025,
            period="0A",
            operation=operation,
        )
        # Verification reads the taxpayer from the stored record: the filer declares work income only.
        _seed_m100_profile_facts(profile.bucket_id, profile.repository)
        with bundled_indexed_authority().operation() as operation:
            report = verify_modelo_revision_with_preconditions(
                revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                verification_repositories=build_test_verification_repository_bundle(),
                actor="operator-test",
                settings=ready_clave_settings("X0001500M"),
                clock=_CLOCK,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report

    withholding_pagos = {"111", "115", "123", "130", "131", "180", "184", "190", "193"}
    blocked = {
        modelo
        for finding in report.findings
        if finding.kind is ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN
        for modelo in withholding_pagos
        if finding.message_facts.get("source_modelo") == modelo
    }
    # The M100->M100 prior-year self-carry is a separate first-filer concern, not a withholding dep.
    assert not blocked, f"salaried M100 must not be cross-period-blocked on withholding/pagos deps, got {blocked}"


def test_verify_salaried_taxpayer_m100_with_zero_prior_bin_is_complete(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A salaried M100 with explicit zero prior BIN is filable without prior M100 evidence."""
    zero_binding = "renta-base-liquidable-negativa-general-anterior"
    retenciones_trabajo_binding = "renta-retencion-soportada-trabajo"
    retenciones_trabajo_casilla = "0596"
    retenciones_trabajo_amount = Decimal("4200.00")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_SALARIED_M100_ZERO_BIN_PROFILE_ID) as profile:
        _seed_m100_profile_facts(profile.bucket_id, profile.repository)
        # The employer's certificate; the profile declares only work income, so no other credit class is owed.
        seed_payer_certificate(
            operation=operation,
            taxpayer_tax_id="X0001500M",
            ejercicio=2025,
            payer_tax_id="B00010082",
            income_class=RetencionSoportadaClase.TRABAJO,
            retencion=retenciones_trabajo_amount,
            importe_integro_dinerario=Decimal("32000.00"),
            gastos_deducibles=Decimal("2100.00"),
        )
        snapshot = published_authority_operation().snapshot("100", filing_year=2025, period="0A")
        work_unit = create_work_unit(
            bucket_id=profile.bucket_id,
            modelo="100",
            filing_year=2025,
            period=Period.from_year_and_code(2025, "0A"),
            revision_id=snapshot.revision.id,
            clock=_CLOCK,
            ports=WorkLifecyclePorts(
                work_unit_repository=WorkUnitCatalogueRepository(),
                bucket_event_repository=BucketEventHistoryRepository(),
            ),
            operation=operation,
        )
        with bundled_indexed_authority().operation() as operation:
            revision = calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                ports=build_calculation_action_ports(bucket_id=work_unit.bucket_id, operation=operation),
                actor="operator-test",
                casilla_inputs={
                    "0014": Decimal("0"),
                    "0015": Decimal("0"),
                    "0016": Decimal("0"),
                },
                binding_values={
                    zero_binding: Decimal("0"),
                    "renta-base-liquidable-negativa-general-em4-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-gyp-ahorro-em4-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-gyp-ahorro-em3-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-gyp-ahorro-em2-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-gyp-ahorro-em1-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-rcm-ahorro-em4-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-rcm-ahorro-em3-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-rcm-ahorro-em2-pendiente-inicio": Decimal("0"),
                    "renta-saldo-negativo-rcm-ahorro-em1-pendiente-inicio": Decimal("0"),
                    "renta-base-liquidable-negativa-general-em3-pendiente-inicio": Decimal("0"),
                    "renta-base-liquidable-negativa-general-em2-pendiente-inicio": Decimal("0"),
                    **UNSTATED_WORK_INCOME_AS_ZERO,
                },
                clock=_CLOCK,
            ).revision
        assert Decimal(revision.casilla_values[retenciones_trabajo_casilla]) == retenciones_trabajo_amount
        assert Decimal(revision.binding_overrides[retenciones_trabajo_binding]) == retenciones_trabajo_amount
        revision_id = revision.calculation_revision_id
        salaried = general_iva_workflow_profile().model_copy(
            update={
                "entity_type": EntityType.from_registry("natural_person"),
                "irpf_income_categories": frozenset({IrpfIncomeCategory.from_registry("trabajo")}),
            },
        )
        with bundled_indexed_authority().operation() as operation:
            report = verify_modelo_revision_with_preconditions(
                revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                verification_repositories=build_test_verification_repository_bundle(),
                actor="operator-test",
                workflow_profile=salaried,
                settings=ready_clave_settings("X0001500M"),
                clock=_CLOCK,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report

    assert report.granted_verificado_completo is True
    assert not any(
        finding.kind is ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN for finding in report.findings
    )
    # The not-applicable advisory directs the operator to enter suffered
    # retenciones via the --binding source rather than --casilla. Its prose is
    # localised (the runtime resolves the Spanish catalogue string, e.g. "no
    # aplicables" / "--binding CLAVE=VALOR"), so assert on the locale-stable CLI
    # flag tokens the guidance names in every locale, not the English wording.
    assert any(
        finding.kind is ModeloVerificationFindingKind.ADVISORY
        and finding.message_locale_key == "application.modelo.findings.cross_period_modelo_not_applicable.message"
        for finding in report.findings
    )
    assert any(
        finding.kind is ModeloVerificationFindingKind.ADVISORY
        and finding.message_locale_key == "application.modelo.findings.cross_period_zero_value_previous_filing"
        for finding in report.findings
    )


def test_file_modelo_390_passes_clean_state_with_imported_bound_justificantes(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_CROSS_PERIOD_390_IMPORTED_PROFILE_ID) as profile:
        _seed_ready_profile(profile.bucket_id, profile.repository, modelo="390")
        target_snapshot = published_authority_operation().snapshot("390", filing_year=2025, period="0A")
        observations = CalculationObservationRepository()
        requirements_by_source: dict[tuple[str, int, str], set[CasillaId]] = {}
        for requirement in cross_period_dependency_requirements(target_snapshot):
            requirements_by_source.setdefault(
                (requirement.source_modelo, requirement.filing_year, requirement.period.registry_token),
                set(),
            ).update(requirement.source_casilla_ids)

        for (source_modelo, filing_year, period), source_casilla_ids in sorted(requirements_by_source.items()):
            source_snapshot = published_authority_operation().snapshot(
                source_modelo,
                filing_year=filing_year,
                period=period,
            )
            source_work_unit = create_work_unit(
                bucket_id=profile.bucket_id,
                modelo=source_modelo,
                filing_year=filing_year,
                period=Period.from_year_and_code(filing_year, period),
                revision_id=source_snapshot.revision.id,
                clock=_CLOCK,
                ports=WorkLifecyclePorts(
                    work_unit_repository=WorkUnitCatalogueRepository(),
                    bucket_event_repository=BucketEventHistoryRepository(),
                ),
                operation=operation,
            )
            casilla_values = {
                casilla_id: Decimal(index + 1) for index, casilla_id in enumerate(sorted(source_casilla_ids))
            }
            source_headers = ()
            if source_modelo == "303":
                casilla_values, source_headers = modelo_303_filed_disposition(
                    casilla_values, source_locator=f"JUST{source_modelo}{filing_year}{period}"
                )
            registry_observations = registry_grounded_observations(
                modelo=source_modelo,
                filing_year=filing_year,
                period=period,
                casilla_values=casilla_values,
            )
            evidence_reference_id = f"JUST{source_modelo}{filing_year}{period}"
            persist_justificante_metadata(
                evidence_reference_id,
                modelo=source_modelo,
                filing_year=filing_year,
                period=period,
                captured_at=_CLOCK,
            )
            if source_modelo == "303":
                filing_instance_evidence = general_m303_filing_evidence(
                    Period.from_year_and_code(filing_year, period),
                    reference="test:cross-period-clean-state:imported-m303",
                    operation=operation,
                )
                calculation_revision_id = derive_calculation_revision_id(
                    work_unit_id=source_work_unit.work_unit_id,
                    input_values_by_casilla_id={},
                    binding_overrides={},
                    relation_overrides={},
                    casilla_values=casilla_values,
                    filing_instance_evidence=filing_instance_evidence,
                    source_provenance=(),
                )
                calculation_repository = CalculationRevisionCatalogueRepository()
                calculation_repository.save(
                    upsert_calculation_revision(
                        calculation_repository.load(operation=operation),
                        CalculationRevision(
                            calculation_revision_id=calculation_revision_id,
                            work_unit_id=source_work_unit.work_unit_id,
                            registry_snapshot_ref=RegistrySnapshotRef(
                                modelo=source_work_unit.modelo,
                                revision_id=source_work_unit.revision_id,
                                modelo_year=source_work_unit.filing_year,
                                period=source_work_unit.period.registry_token,
                            ),
                            state=CalculationRevisionState.PRESENTADO,
                            casilla_values=casilla_values,
                            observations=registry_observations,
                            created_at=_CLOCK,
                            updated_at=_CLOCK,
                            verified_at=_CLOCK,
                            verified_by="aeat-import-test",
                            filed_at=_CLOCK,
                            filed_by="aeat-import-test",
                            filing_instance_evidence=filing_instance_evidence,
                            source_provenance=(),
                        ),
                        authority=operation,
                    ),
                    operation=operation,
                )
                filing_record_id = derive_filing_record_id(
                    work_unit_id=source_work_unit.work_unit_id,
                    calculation_revision_id=calculation_revision_id,
                    filed_by="aeat-import-test",
                )
                filing_repository = ModeloRecordCatalogueRepository()
                filing_repository.save(
                    upsert_filing_record(
                        filing_repository.load(operation=operation),
                        ModeloRecord(
                            filing_record_id=filing_record_id,
                            work_unit_id=source_work_unit.work_unit_id,
                            calculation_revision_id=calculation_revision_id,
                            bucket_id=profile.bucket_id,
                            modelo=source_modelo,
                            filing_year=filing_year,
                            period=Period.from_year_and_code(filing_year, period),
                            filed_at=_CLOCK,
                            filed_by="aeat-import-test",
                            origin=FilingOrigin.AEAT,
                            confirmation=AeatConfirmationState.CONFIRMADA,
                            declaration_kind=FilingDeclarationKind.ORIGINAL,
                            external_evidence=ExternalEvidence(
                                kind=ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
                                reference_id=evidence_reference_id,
                                imported_at=_CLOCK,
                            ),
                        ),
                    ),
                    operation=operation,
                )
            else:
                import_external_filing_evidence(
                    work_unit_id=source_work_unit.work_unit_id,
                    casilla_values=casilla_values,
                    evidence_kind=ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
                    evidence_reference_id=evidence_reference_id,
                    actor="aeat-import-test",
                    observation_repository=observations,
                    expected_tax_id="X0001500M",
                    clock=_CLOCK,
                    operation=operation,
                )
            observations.save(
                observations.prepare_observation_envelope(
                    RegistryModeloObservation(
                        modelo=source_modelo,
                        filing_year=filing_year,
                        period=period,
                        observations=registry_observations,
                    ),
                    source_kind="aeat_sede_justificante",
                    captured_at=_CLOCK,
                    source_headers=source_headers,
                    stamped_revision_id=source_snapshot.revision.id,
                    source_metadata={
                        "aeat_register_status": "ALTA",
                        "aeat_expediente_id": f"EXP-{source_modelo}-{filing_year}-{period}",
                        "aeat_justificante_csv": evidence_reference_id,
                        "authenticated_identity": "X0001500M",
                    },
                    operation=operation,
                )
            )

        revision_id = _seed_verified_revision(
            bucket_id=profile.bucket_id,
            modelo="390",
            filing_year=2025,
            period="0A",
            operation=operation,
        )

        with bundled_indexed_authority().operation() as operation:
            filing = file_modelo_revision(
                revision_id,
                approved_verification_report_id=_fixture_report_id(revision_id),
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                ports=build_filing_action_ports(bucket_id=profile.bucket_id, operation=operation),
                actor="operator-test",
                workflow_profile=general_iva_workflow_profile(),
                operation=operation,
                clock=_CLOCK,
            ).record

    assert filing.modelo == "390"
    assert filing.filing_year == 2025
    assert filing.period == Period.from_year_and_code(2025, "0A")
    assert filing.status is ModeloRecordStatus.VIGENTE


def test_file_refuses_modelo_353_when_expected_member_roster_is_incomplete(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_CROSS_PERIOD_353_PROFILE_ID) as profile:
        snapshot = published_authority_operation().snapshot("353", filing_year=2026, period=_GROUP_PERIOD)
        requirement = next(
            item for item in cross_period_dependency_requirements(snapshot) if item.requires_member_fan_in
        )
        CalculationObservationRepository().save(
            CalculationObservationRepository().prepare_observation_envelope(
                RegistryModeloObservation(
                    modelo="322",
                    filing_year=2026,
                    period=_GROUP_PERIOD,
                    observations=registry_grounded_observations(
                        modelo="322",
                        filing_year=2026,
                        period=_GROUP_PERIOD,
                        casilla_values={
                            casilla_id: Decimal(index + 1)
                            for index, casilla_id in enumerate(requirement.source_casilla_ids)
                        },
                    ),
                ),
                source_kind="aeat_sede_justificante",
                captured_at=_CLOCK,
                member_nif="A00010009",
                stamped_revision_id=revision_id_for_observation(
                    RegistryModeloObservation(
                        modelo="322",
                        filing_year=2026,
                        period=_GROUP_PERIOD,
                        observations=registry_grounded_observations(
                            modelo="322",
                            filing_year=2026,
                            period=_GROUP_PERIOD,
                            casilla_values={
                                casilla_id: Decimal(index + 1)
                                for index, casilla_id in enumerate(requirement.source_casilla_ids)
                            },
                        ),
                    )
                ),
                operation=operation,
            )
        )
        revision_id = _seed_verified_revision(
            bucket_id=profile.bucket_id,
            modelo="353",
            filing_year=2026,
            period=_GROUP_PERIOD,
            operation=operation,
        )

        with (
            pytest.raises(ModeloCrossPeriodCleanStateError) as exc_info,
            bundled_indexed_authority().operation() as operation,
        ):
            file_modelo_revision(
                revision_id,
                approved_verification_report_id=_fixture_report_id(revision_id),
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                ports=build_filing_action_ports(bucket_id=profile.bucket_id, operation=operation),
                actor="operator-test",
                workflow_profile=general_iva_workflow_profile(),
                operation=operation,
                cross_period_expected_member_sets=(
                    CrossPeriodExpectedMemberSet(
                        source_modelo="322",
                        filing_year=2026,
                        period=Period.from_year_and_code(2026, _GROUP_PERIOD),
                        member_nifs=("A00010009", "B00000001"),
                    ),
                ),
                clock=_CLOCK,
            )

    failure = exc_info.value.precondition_failure
    assert failure is not None
    blocker_codes = str(failure.verdict.evidence[0].values["blocker_codes"]).split("|")
    assert "incomplete_group_member_coverage" in blocker_codes
    assert "missing_expected_group_member_roster" not in blocker_codes


def test_file_uses_profile_group_roster_for_modelo_353_member_fan_in(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_CROSS_PERIOD_353_ROSTER_PROFILE_ID) as profile:
        snapshot = published_authority_operation().snapshot("353", filing_year=2026, period=_GROUP_PERIOD)
        requirement = next(
            item for item in cross_period_dependency_requirements(snapshot) if item.requires_member_fan_in
        )
        CalculationObservationRepository().save(
            CalculationObservationRepository().prepare_observation_envelope(
                RegistryModeloObservation(
                    modelo="322",
                    filing_year=2026,
                    period=_GROUP_PERIOD,
                    observations=registry_grounded_observations(
                        modelo="322",
                        filing_year=2026,
                        period=_GROUP_PERIOD,
                        casilla_values={
                            casilla_id: Decimal(index + 1)
                            for index, casilla_id in enumerate(requirement.source_casilla_ids)
                        },
                    ),
                ),
                source_kind="aeat_sede_justificante",
                captured_at=_CLOCK,
                member_nif="A00010009",
                stamped_revision_id=revision_id_for_observation(
                    RegistryModeloObservation(
                        modelo="322",
                        filing_year=2026,
                        period=_GROUP_PERIOD,
                        observations=registry_grounded_observations(
                            modelo="322",
                            filing_year=2026,
                            period=_GROUP_PERIOD,
                            casilla_values={
                                casilla_id: Decimal(index + 1)
                                for index, casilla_id in enumerate(requirement.source_casilla_ids)
                            },
                        ),
                    )
                ),
                operation=operation,
            )
        )
        revision_id = _seed_verified_revision(
            bucket_id=profile.bucket_id,
            modelo="353",
            filing_year=2026,
            period=_GROUP_PERIOD,
            operation=operation,
        )
        filing_profile = general_iva_workflow_profile().model_copy(
            update={
                "cross_period_group_member_rosters": (
                    CrossPeriodGroupMemberRoster(
                        source_modelo="322",
                        filing_year=2026,
                        period=Period.from_year_and_code(2026, _GROUP_PERIOD),
                        member_nifs=("A00010009", "B00010082"),
                    ),
                ),
            },
        )

        with (
            pytest.raises(ModeloCrossPeriodCleanStateError) as exc_info,
            bundled_indexed_authority().operation() as operation,
        ):
            file_modelo_revision(
                revision_id,
                approved_verification_report_id=_fixture_report_id(revision_id),
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                ports=build_filing_action_ports(bucket_id=profile.bucket_id, operation=operation),
                actor="operator-test",
                workflow_profile=filing_profile,
                operation=operation,
                clock=_CLOCK,
            )

    failure = exc_info.value.precondition_failure
    assert failure is not None
    blocker_codes = str(failure.verdict.evidence[0].values["blocker_codes"]).split("|")
    assert "incomplete_group_member_coverage" in blocker_codes
    assert "missing_expected_group_member_roster" not in blocker_codes


def test_no_prior_obligation_provenance_never_has_official_source_capability() -> None:
    """Honesty: pre-activity suppression provenance is never official.

    The no-prior-obligation facet records a SUPPRESSION (no obligation existed),
    not a filing's AEAT evidence. None of its enum values - the facet
    discriminator, the operator-declared provenance, or the censo-corroborated
    provenance - may ever gain official-AEAT source capability. Were any
    admitted, an unevidenced pre-activity scoping could masquerade as official
    AEAT evidence and launder a dependent filing past the evidence gate.
    """
    for kind in NoPriorObligationProvenanceKind:
        assert not is_official_aeat_observation_source(kind.value)
    assert {kind for kind in ObservationSourceKind if kind.is_official_aeat} == {
        ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE,
        ObservationSourceKind.AEAT_SEDE_LIVE_CAPTURE,
        ObservationSourceKind.AEAT_CSV_REGISTER,
    }
    assert not is_official_aeat_observation_source("mixed")
    assert not is_official_aeat_observation_source("unknown_source")


def test_first_local_filing_still_persists_under_non_official_app_filing() -> None:
    """Honesty: the first local filing stays non-official ``app_filing``.

    The first-filer fix scopes a pre-activity DEMAND for evidence out of the graph;
    it never mints evidence. The local ``file`` flow still stamps its persisted
    observation as the non-official ``app_filing`` source kind, so a later dependent
    period still demands real AEAT evidence of that filing - the
    ``no-silent-under-declaration`` invariant is unchanged.
    """
    assert APP_FILING_SOURCE_KIND == "app_filing"
    assert not APP_FILING_SOURCE_KIND.is_official_aeat
