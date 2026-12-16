"""Workflow-boundary tests for cross-period clean-state filing gates."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import pytest
from pydantic import AnyHttpUrl, TypeAdapter

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

from ....adapters.inbound.pdf.source_provenance import source_pdf_reference_path
from ....adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ....adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from ....adapters.persistence.profile.justificante import JustificanteRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.profile.tests.modelo_303_filed_disposition import modelo_303_filed_disposition
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.storage.operator_scope import build_operator_scope_ports
from ....adapters.persistence.storage.tests.profile_capsule_runtime import (
    bound_test_profile_record,
    seed_test_profile_record,
)
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.calculations.cross_period_clean_state import cross_period_dependency_requirements
from ....application.calculations.cross_period_models import (
    CrossPeriodCleanStateBlocker,
    CrossPeriodCleanStateVerdict,
    CrossPeriodDependencyEvidence,
    CrossPeriodDependencyOrigin,
    CrossPeriodDependencyRequirement,
)
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence
from ....application.modelo.action_errors import ModeloCrossPeriodCleanStateError
from ....application.modelo.calculation_screen import calculation_screen_stamp
from ....application.modelo.external_import_actions import import_external_filing_evidence
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.verification_cross_period import (
    cross_period_clean_state_findings,
    require_cross_period_clean_state,
)
from ....application.modelo.verification_repository_ports import VerificationRepositoryBundle
from ....application.modelo.work_lifecycle import create_work_unit
from ....application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from ....application.operator_actions.models import PreconditionVerdict
from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.buckets.event import BucketEventType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.bindings import RegistryModeloObservation
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.registry_observations import registry_grounded_observations
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ....domain.justificante.schema import Justificante
from ....domain.modelos.calculation_repository import upsert_calculation_revision
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.codes import ModeloCode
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
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ....tests.aeat_literal_fixtures import justificante_cotejo_url

_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET_ID = "39039039-0390-4390-8390-390390390390"
_CLOCK = datetime(2026, 6, 5, 11, 0, 0, tzinfo=UTC)
_M303_SOURCE_CASILLA_01: CasillaId = validated_casilla_id("01", surface="_M303_SOURCE_CASILLA_01")


def workflow_profile() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id="X0001500M",
        iva_regime=IVARegime("GENERAL"),
    )


def _store_ready_profile_record(*, activity_start_date: str | None = None) -> None:
    seed_test_profile_record(
        create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=_BUCKET_ID,
            facts=persona_facts_beneath(
                (
                    UserProfileFact(path="identity.tax_id", value=str(workflow_profile().tax_id)),
                    UserProfileFact(path="identity.name", value="Test"),
                    UserProfileFact(path="identity.surnames", value="Operator"),
                    UserProfileFact(path="activities.description", value="design"),
                    UserProfileFact(path="iva.regime", value=IVARegime("GENERAL").value),
                    *(
                        (UserProfileFact(path="censo.activity_start_date", value=activity_start_date),)
                        if activity_start_date is not None
                        else ()
                    ),
                )
            ),
            created_at=_CLOCK,
            updated_at=_CLOCK,
            context=profile_creation_context_for_test(),
        ),
    )


def _store_complete_record_predating_the_alta_date_rule() -> None:
    """Store a setup-complete activity filer that states no alta date, as completed before the rule owed it.

    Completing setup now refuses an activity filer without
    ``censo.activity_start_date``, but a record completed before that rule
    stays complete: the repository's fact write keeps the setup state and owes
    completeness to no one. The record is completed with its alta date, then
    that one fact is written away through the same repository door.
    """
    _store_ready_profile_record()
    identity = UUID(_BUCKET_ID)
    with bound_test_profile_record(identity) as repository:
        current = repository.load(identity)
        repository.apply_fact_changes(
            identity,
            facts=tuple(fact for fact in current.facts if fact.path != "censo.activity_start_date"),
            expected_revision=current.record_revision,
            expected_content_digest=current.content_digest,
            event_type=BucketEventType.PROFILE_VALUES_UPDATED,
            event_payload={},
            now=datetime.now(UTC),
        )
        stored = repository.load(identity)
    assert stored.setup_state is ProfileSetupState.COMPLETE
    assert all(fact.path != "censo.activity_start_date" for fact in stored.facts)


def _persist_390_draft(
    *,
    work_unit_repository: WorkUnitCatalogueRepository,
    calculation_repository: CalculationRevisionCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> str:
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo="390",
        filing_year=2025,
        period=Period.from_year_and_code(2025, "0A"),
        revision_id="2025",
    )
    work_unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode("390"),
        filing_year=2025,
        period=Period.from_year_and_code(2025, "0A"),
        revision_id="2025",
        name="390-2025-0A",
        created_at=_CLOCK,
        updated_at=_CLOCK,
    )
    casilla_values: dict[CasillaId, Decimal] = {}
    operation = published_authority_operation()
    screen_stamp = calculation_screen_stamp(
        operation.snapshot("390", filing_year=2025, period=work_unit.period.registry_token), operation=operation
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values=casilla_values,
        filing_instance_evidence=None,
        source_provenance=(),
        screen_stamp=screen_stamp,
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.BORRADOR,
        casilla_values=casilla_values,
        created_at=_CLOCK,
        updated_at=_CLOCK,
        filing_instance_evidence=None,
        source_provenance=(),
        screen_stamp=screen_stamp,
    )
    # The seeded revision stands in for a calculation, which makes it the work unit's current one.
    work_unit = work_unit.model_copy(update={"current_calculation_revision_id": revision_id})
    work_unit_repository.save(upsert_work_unit(work_unit_repository.load(), work_unit))
    calculation_repository.save(
        upsert_calculation_revision(calculation_repository.load(operation=operation), revision, authority=operation),
        operation=operation,
    )
    return revision_id


def _verification_repositories(
    *,
    work_unit_repository: WorkUnitCatalogueRepository,
    calculation_repository: CalculationRevisionCatalogueRepository,
    filing_repository: ModeloRecordCatalogueRepository,
    verification_repository: VerificationReportCatalogueRepository,
    observation_repository: CalculationObservationRepository,
    bucket_event_repository: BucketEventHistoryRepository,
) -> VerificationRepositoryBundle:
    """Compose the complete bundle while retaining every fixture repository."""
    return replace(
        build_test_verification_repository_bundle(),
        work_unit=work_unit_repository,
        calculation=calculation_repository,
        filing=filing_repository,
        verification=verification_repository,
        observation=observation_repository,
        bucket_event=bucket_event_repository,
    )


class _FixtureRepositories(NamedTuple):
    work_units: WorkUnitCatalogueRepository
    calculations: CalculationRevisionCatalogueRepository
    filings: ModeloRecordCatalogueRepository
    reports: VerificationReportCatalogueRepository
    observations: CalculationObservationRepository
    events: BucketEventHistoryRepository


def _fixture_repositories(objects: SecureObjectRepository) -> _FixtureRepositories:
    """Open the verification fixture's catalogues over one profile's secure objects."""
    return _FixtureRepositories(
        work_units=WorkUnitCatalogueRepository(objects=objects),
        calculations=CalculationRevisionCatalogueRepository(objects=objects, bucket_id=_BUCKET_ID),
        filings=ModeloRecordCatalogueRepository(objects=objects, bucket_id=_BUCKET_ID),
        reports=VerificationReportCatalogueRepository(objects=objects, bucket_id=_BUCKET_ID),
        observations=CalculationObservationRepository(objects=objects),
        events=BucketEventHistoryRepository(objects=objects),
    )


def _verify_with_fixture_repositories(
    revision_id: str,
    *,
    work_units: WorkUnitCatalogueRepository,
    calculations: CalculationRevisionCatalogueRepository,
    filings: ModeloRecordCatalogueRepository,
    reports: VerificationReportCatalogueRepository,
    observations: CalculationObservationRepository,
    events: BucketEventHistoryRepository,
    taxpayer: TaxpayerProfile,
) -> VerificationReport:
    """Verify one revision over the fixture repositories under a freshly pinned authority."""
    with bundled_indexed_authority().operation() as operation:
        return verify_modelo_revision_with_preconditions(
            revision_id,
            certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
            verification_repositories=_verification_repositories(
                work_unit_repository=work_units,
                calculation_repository=calculations,
                filing_repository=filings,
                verification_repository=reports,
                observation_repository=observations,
                bucket_event_repository=events,
            ),
            actor="test-operator",
            workflow_profile=taxpayer,
            clock=_CLOCK,
            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            operation=operation,
        ).report


def _source_values(period: str, source_casilla_ids: tuple[CasillaId, ...]) -> dict[CasillaId, Decimal]:
    period_ordinal = {"1T": 1, "2T": 2, "3T": 3, "4T": 4}[period]
    return {casilla_id: Decimal(period_ordinal * (index + 1)) for index, casilla_id in enumerate(source_casilla_ids)}


def _persist_justificante_metadata(csv: str, *, modelo: str, period: str, filing_year: int) -> None:
    pdf_bytes = f"%PDF-1.4\n% synthetic justificante {csv}\n%%EOF\n".encode()
    source_pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    JustificanteRepository().save(
        Justificante(
            csv=csv,
            modelo=modelo,
            period=Period.from_year_and_code(filing_year, period),
            ejercicio=str(filing_year),
            presentation_id=None,
            presented_at=_CLOCK,
            tax_id="X0001500M",
            total_a_ingresar=None,
            total_a_devolver=None,
            verification_url=TypeAdapter(AnyHttpUrl).validate_python(justificante_cotejo_url(csv)),
            source_pdf_path=source_pdf_reference_path(source_pdf_sha256),
            source_pdf_sha256=source_pdf_sha256,
            parsed_at=_CLOCK,
        ),
    )


def _seed_303_cross_period_sources(
    *,
    work_unit_repository: WorkUnitCatalogueRepository,
    calculation_repository: CalculationRevisionCatalogueRepository,
    filing_repository: ModeloRecordCatalogueRepository,
    observation_repository: CalculationObservationRepository,
    bucket_event_repository: BucketEventHistoryRepository,
    csv_periods: set[str],
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot = published_authority_operation().snapshot("390", filing_year=2025, period="0A")
    source_casilla_ids_by_period: dict[str, set[CasillaId]] = {}
    for requirement in cross_period_dependency_requirements(snapshot):
        source_casilla_ids_by_period.setdefault(
            requirement.period.registry_token,
            set(),
        ).update(requirement.source_casilla_ids)

    for period, source_casilla_ids in sorted(source_casilla_ids_by_period.items()):
        evidence_kind = (
            ExternalEvidenceKind.AEAT_CSV_REGISTER
            if period in csv_periods
            else ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF
        )
        evidence_reference_id = f"AEATCSV{period}"
        source_snapshot = published_authority_operation().snapshot("303", filing_year=2025, period=period)
        if evidence_kind is ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF:
            _persist_justificante_metadata(evidence_reference_id, modelo="303", period=period, filing_year=2025)
        work_unit = create_work_unit(
            bucket_id=_BUCKET_ID,
            modelo="303",
            filing_year=2025,
            period=Period.from_year_and_code(2025, period),
            revision_id=source_snapshot.revision.id,
            ports=WorkLifecyclePorts(
                work_unit_repository=work_unit_repository, bucket_event_repository=bucket_event_repository
            ),
            clock=_CLOCK,
            operation=operation,
        )
        values, source_headers = modelo_303_filed_disposition(
            _source_values(period, tuple(sorted(source_casilla_ids))),
            source_locator=evidence_reference_id,
        )
        if evidence_kind is ExternalEvidenceKind.AEAT_CSV_REGISTER:
            _seed_source_filing_record_without_import_flow(
                work_unit=work_unit,
                casilla_values=values,
                evidence_kind=evidence_kind,
                evidence_reference_id=evidence_reference_id,
                calculation_repository=calculation_repository,
                filing_repository=filing_repository,
                operation=operation,
            )
        else:
            import_external_filing_evidence(
                work_unit_id=work_unit.work_unit_id,
                casilla_values=values,
                evidence_kind=evidence_kind,
                evidence_reference_id=evidence_reference_id,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period,
                    reference=f"test:cross-period-gates:{period}",
                    operation=operation,
                ),
                work_unit_repository=work_unit_repository,
                calculation_repository=calculation_repository,
                filing_repository=filing_repository,
                bucket_event_repository=bucket_event_repository,
                observation_repository=observation_repository,
                expected_tax_id="X0001500M",
                clock=_CLOCK,
                operation=operation,
            )
        observation_repository.save(
            observation_repository.prepare_observation_envelope(
                RegistryModeloObservation(
                    modelo="303",
                    filing_year=2025,
                    period=period,
                    observations=registry_grounded_observations(
                        modelo="303",
                        filing_year=2025,
                        period=period,
                        casilla_values=values,
                    ),
                ),
                source_kind="aeat_sede_justificante",
                source_headers=source_headers,
                captured_at=_CLOCK,
                stamped_revision_id=source_snapshot.revision.id,
                source_metadata={
                    "aeat_register_status": "ALTA",
                    "aeat_expediente_id": f"EXP-303-2025-{period}",
                    "aeat_justificante_csv": evidence_reference_id,
                    "authenticated_identity": "X0001500M",
                },
                operation=operation,
            )
        )


def _seed_source_filing_record_without_import_flow(
    *,
    work_unit: WorkUnit,
    casilla_values: dict[CasillaId, Decimal],
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
    calculation_repository: CalculationRevisionCatalogueRepository,
    filing_repository: ModeloRecordCatalogueRepository,
    operation: PinnedAuthorityOperation,
) -> None:
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values=casilla_values,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revisions = calculation_repository.load(operation=operation)
    calculation_repository.save(
        upsert_calculation_revision(
            revisions,
            CalculationRevision(
                calculation_revision_id=revision_id,
                work_unit_id=work_unit.work_unit_id,
                registry_snapshot_ref=RegistrySnapshotRef(
                    modelo=work_unit.modelo,
                    revision_id=work_unit.revision_id,
                    modelo_year=work_unit.filing_year,
                    period=work_unit.period.registry_token,
                ),
                state=CalculationRevisionState.PRESENTADO,
                casilla_values=casilla_values,
                observations=registry_grounded_observations(
                    modelo=str(work_unit.modelo),
                    filing_year=work_unit.filing_year,
                    period=work_unit.period.registry_token,
                    casilla_values=casilla_values,
                ),
                created_at=_CLOCK,
                updated_at=_CLOCK,
                verified_at=_CLOCK,
                verified_by="aeat-import-test",
                filed_at=_CLOCK,
                filed_by="aeat-import-test",
                filing_instance_evidence=None,
                source_provenance=(),
            ),
            authority=operation,
        ),
        operation=operation,
    )
    filing_id = derive_filing_record_id(
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=revision_id,
        filed_by="aeat-import-test",
    )
    filings = filing_repository.load(operation=operation)
    filing_repository.save(
        upsert_filing_record(
            filings,
            ModeloRecord(
                filing_record_id=filing_id,
                work_unit_id=work_unit.work_unit_id,
                calculation_revision_id=revision_id,
                bucket_id=work_unit.bucket_id,
                modelo=ModeloCode(str(work_unit.modelo)),
                filing_year=work_unit.filing_year,
                period=work_unit.period,
                filed_at=_CLOCK,
                filed_by="aeat-import-test",
                origin=FilingOrigin.AEAT,
                confirmation=AeatConfirmationState.CONFIRMADA,
                declaration_kind=FilingDeclarationKind.ORIGINAL,
                status=ModeloRecordStatus.VIGENTE,
                external_evidence=ExternalEvidence(
                    kind=evidence_kind,
                    reference_id=evidence_reference_id,
                    imported_at=_CLOCK,
                ),
            ),
        ),
        operation=operation,
    )


def _clean_state_repair_evidence(
    blockers: tuple[CrossPeriodCleanStateBlocker, ...],
    *,
    missing_member_nifs: tuple[str, ...] = (),
    unexpected_member_nifs: tuple[str, ...] = (),
) -> CrossPeriodDependencyEvidence:
    return CrossPeriodDependencyEvidence(
        requirement=CrossPeriodDependencyRequirement(
            source_modelo="303",
            filing_year=2025,
            period=Period.from_year_and_code(2025, "1T"),
            source_casilla_ids=(_M303_SOURCE_CASILLA_01,),
            origin=CrossPeriodDependencyOrigin.PREVIOUS_FILING_BINDING,
            origin_ids=("binding-303-casilla-01",),
            legal_refs=("ley-58-2003:art-119",),
            source_refs=("aeat-modelo-303-procedure",),
        ),
        missing_member_nifs=missing_member_nifs,
        unexpected_member_nifs=unexpected_member_nifs,
        blockers=blockers,
    )


def _clean_state_repair_verdict(
    evidence: CrossPeriodDependencyEvidence,
) -> CrossPeriodCleanStateVerdict:
    return CrossPeriodCleanStateVerdict(
        bucket_id=_BUCKET_ID,
        target_modelo="390",
        target_filing_year=2025,
        target_period=Period.from_year_and_code(2025, "0A"),
        dependencies=(evidence,),
    )


def test_cross_period_clean_state_blockers_remain_factual_without_recovery_prose(
    *, operation: PinnedAuthorityOperation
) -> None:
    evidence = _clean_state_repair_evidence(
        (CrossPeriodCleanStateBlocker.MISSING_EXPECTED_GROUP_MEMBER_ROSTER,),
        missing_member_nifs=(),
        unexpected_member_nifs=(),
    )

    (finding,) = cross_period_clean_state_findings(_clean_state_repair_verdict(evidence), authority=operation)

    assert finding.severity.value == "blocking"
    assert "missing_expected_group_member_roster" in str(finding.message_facts["blocker_codes"]).split("|")
    assert "next_action" not in finding.model_dump(mode="json")


def test_verify_modelo_390_persists_cross_period_clean_state_blockers_when_prior_filings_are_missing(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _store_ready_profile_record()
        objects = profile.repository
        work_units, calculations, filings, reports, observations, events = _fixture_repositories(objects)
        revision_id = _persist_390_draft(
            work_unit_repository=work_units, calculation_repository=calculations, operation=operation
        )

        report = _verify_with_fixture_repositories(
            revision_id,
            work_units=work_units,
            calculations=calculations,
            filings=filings,
            reports=reports,
            observations=observations,
            events=events,
            taxpayer=workflow_profile(),
        )
        stored_reports = reports.load().for_calculation_revision(revision_id)

    cross_period_findings = tuple(
        finding for finding in report.findings if finding.kind.value == "cross_period_dependency_unclean"
    )
    assert report.granted_verificado_completo is False
    assert cross_period_findings
    assert any(
        finding.message_facts.get("source_modelo") == "303"
        and "missing_observation" in str(finding.message_facts["blocker_codes"]).split("|")
        for finding in cross_period_findings
    )
    assert all("next_action" not in finding.model_dump(mode="json") for finding in cross_period_findings)
    assert len(stored_reports) == 1
    assert stored_reports[0] == report


def test_verify_modelo_390_refuses_csv_register_prior_filing_without_justificante(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _store_ready_profile_record()
        objects = profile.repository
        work_units, calculations, filings, reports, observations, events = _fixture_repositories(objects)
        _seed_303_cross_period_sources(
            work_unit_repository=work_units,
            calculation_repository=calculations,
            filing_repository=filings,
            observation_repository=observations,
            bucket_event_repository=events,
            csv_periods={"1T"},
            operation=operation,
        )
        revision_id = _persist_390_draft(
            work_unit_repository=work_units, calculation_repository=calculations, operation=operation
        )

        report = _verify_with_fixture_repositories(
            revision_id,
            work_units=work_units,
            calculations=calculations,
            filings=filings,
            reports=reports,
            observations=observations,
            events=events,
            taxpayer=workflow_profile(),
        )

    cross_period_findings = tuple(
        finding for finding in report.findings if finding.kind.value == "cross_period_dependency_unclean"
    )
    assert report.granted_verificado_completo is False
    assert any(
        finding.message_facts.get("source_period") == "1T"
        and "missing_external_evidence_record" in str(finding.message_facts["blocker_codes"]).split("|")
        for finding in cross_period_findings
    )


def test_verify_fails_closed_when_profile_records_no_activity_start_date(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """With no activity-start date and missing priors, the gate fails closed.

    A profile that records no ``activity_start_date`` cannot decide whether a
    missing prior filing is pre-activity (no obligation) or a genuinely missing
    filing. When an evidence-missing cross-period dependency blocks, the gate
    surfaces a BLOCKING finding prompting the operator to record the date, rather
    than silently opening. The grant stays refused.

    Verification reads the taxpayer from the stored record. Every activity
    filer completing setup now owes its alta date, so the record that reaches
    this gate is one completed before that rule and never given the date.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _store_complete_record_predating_the_alta_date_rule()
        objects = profile.repository
        work_units, calculations, filings, reports, observations, events = _fixture_repositories(objects)
        revision_id = _persist_390_draft(
            work_unit_repository=work_units, calculation_repository=calculations, operation=operation
        )

        report = _verify_with_fixture_repositories(
            revision_id,
            work_units=work_units,
            calculations=calculations,
            filings=filings,
            reports=reports,
            observations=observations,
            events=events,
            taxpayer=workflow_profile(),
        )

    assert report.granted_verificado_completo is False
    fail_closed_findings = tuple(
        finding
        for finding in report.findings
        if finding.kind.value == "cross_period_dependency_unclean"
        and finding.message_locale_key == "application.modelo.findings.cross_period_activity_start_missing"
    )
    assert fail_closed_findings
    finding = fail_closed_findings[0]
    assert finding.severity.value == "blocking"
    assert "next_action" not in finding.model_dump(mode="json")


def _seed_303_first_quarter(
    repositories: _FixtureRepositories,
    *,
    filing_year: int,
    state: CalculationRevisionState | None,
    operation: PinnedAuthorityOperation,
) -> WorkUnit:
    """Create the 1T Modelo 303 the 390 reads, with a head calculation in ``state`` when one is given."""
    period = Period.from_year_and_code(filing_year, "1T")
    unit = create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=filing_year,
        period=period,
        revision_id=operation.snapshot("303", filing_year=filing_year, period="1T").revision.id,
        ports=WorkLifecyclePorts(
            work_unit_repository=repositories.work_units, bucket_event_repository=repositories.events
        ),
        clock=_CLOCK,
        operation=operation,
    )
    if state is None:
        return unit
    revision_id = derive_calculation_revision_id(
        work_unit_id=unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=None,
        source_provenance=(),
    )
    verified = state is CalculationRevisionState.VERIFICADO_COMPLETO
    repositories.calculations.save(
        upsert_calculation_revision(
            repositories.calculations.load(operation=operation),
            CalculationRevision(
                calculation_revision_id=revision_id,
                work_unit_id=unit.work_unit_id,
                registry_snapshot_ref=RegistrySnapshotRef(
                    modelo=unit.modelo,
                    revision_id=unit.revision_id,
                    modelo_year=unit.filing_year,
                    period=period.registry_token,
                ),
                state=state,
                casilla_values={},
                created_at=_CLOCK,
                updated_at=_CLOCK,
                verified_at=_CLOCK if verified else None,
                verified_by="test-operator" if verified else None,
                filing_instance_evidence=None,
                source_provenance=(),
            ),
            authority=operation,
        ),
        operation=operation,
    )
    unit = unit.model_copy(update={"current_calculation_revision_id": revision_id})
    repositories.work_units.save(upsert_work_unit(repositories.work_units.load(), unit))
    return unit


def _filing_door(
    repositories: _FixtureRepositories, *, operation: PinnedAuthorityOperation
) -> tuple[PreconditionVerdict, dict[str, object]]:
    """Refuse filing the 390 through the real clean-state gate and return its verdict and bound action facts."""
    (target,) = (unit for unit in repositories.work_units.load().values() if str(unit.modelo) == "390")
    with pytest.raises(ModeloCrossPeriodCleanStateError) as refused:
        require_cross_period_clean_state(
            target,
            observation_repository=repositories.observations,
            filing_repository=repositories.filings,
            calculation_repository=repositories.calculations,
            verification_repository=repositories.reports,
            justificante_repository=JustificanteRepository(),
            taxpayer_tax_id=str(workflow_profile().tax_id),
            activity_start_date=date(target.filing_year - 1, 1, 1),
            subject_leaf_key="modelo.work.file",
            operation=operation,
            work_unit_repository=repositories.work_units,
        )
    verdict = refused.value.terminal_precondition_verdict
    assert isinstance(verdict, PreconditionVerdict)
    return verdict, {item.argument_name: item.value for item in verdict.argument_bindings}


def _seeded_390(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> tuple[_FixtureRepositories, int]:
    repositories = _fixture_repositories(objects)
    _persist_390_draft(
        work_unit_repository=repositories.work_units,
        calculation_repository=repositories.calculations,
        operation=operation,
    )
    (target,) = repositories.work_units.load().values()
    return repositories, target.filing_year


def test_filing_a_390_whose_first_quarter_303_does_not_exist_offers_to_create_it(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _store_ready_profile_record()
        repositories, filing_year = _seeded_390(profile.repository, operation=operation)

        verdict, bound = _filing_door(repositories, operation=operation)

    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.work.create"
    assert bound == {"modelo": "303", "period": "1T", "year": filing_year}


@pytest.mark.parametrize(
    ("state", "action_id"),
    [
        (None, "operator.modelo.work.calculate"),
        (CalculationRevisionState.BORRADOR, "operator.modelo.work.verify"),
        (CalculationRevisionState.VERIFICADO_COMPLETO, "operator.modelo.work.file"),
    ],
)
def test_filing_a_390_moves_its_first_quarter_303_on_by_where_it_stands(
    tmp_path: Path,
    state: CalculationRevisionState | None,
    action_id: str,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _store_ready_profile_record()
        repositories, filing_year = _seeded_390(profile.repository, operation=operation)
        first_quarter = _seed_303_first_quarter(repositories, filing_year=filing_year, state=state, operation=operation)

        verdict, bound = _filing_door(repositories, operation=operation)

    assert verdict.action is not None
    assert verdict.action.action_id == action_id
    assert bound == {"work_unit_id": first_quarter.work_unit_id}


def test_filing_a_390_whose_filed_first_quarter_lacks_its_aeat_record_captures_it(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """A 303 filed on a CSV register entry with no justificante is settled by capturing it, not by redoing it."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        _store_ready_profile_record()
        repositories, filing_year = _seeded_390(profile.repository, operation=operation)
        _seed_303_cross_period_sources(
            work_unit_repository=repositories.work_units,
            calculation_repository=repositories.calculations,
            filing_repository=repositories.filings,
            observation_repository=repositories.observations,
            bucket_event_repository=repositories.events,
            csv_periods={"1T"},
            operation=operation,
        )

        verdict, bound = _filing_door(repositories, operation=operation)

    assert verdict.action is not None
    assert verdict.action.action_id == "operator.live.filed.pull"
    assert bound == {"modelos": "303", "period": "1T", "year": filing_year}
