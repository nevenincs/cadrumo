"""Shared real-behavior builders for cross-period clean-state tests."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache

from pydantic import AnyHttpUrl, TypeAdapter

from cadrumo.adapters.inbound.pdf.source_provenance import source_pdf_reference_path
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import CalculationObservationRepository
from cadrumo.adapters.persistence.profile.justificante import JustificanteRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.modelo_303_filed_disposition import modelo_303_filed_disposition
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from cadrumo.application.calculations.cross_period_clean_state import (
    cross_period_dependency_requirements,
    evaluate_cross_period_clean_state,
)
from cadrumo.application.calculations.cross_period_external_evidence import filing_external_evidence_blockers
from cadrumo.application.calculations.cross_period_models import (
    CrossPeriodCleanStateBlocker,
    CrossPeriodCleanStateVerdict,
    CrossPeriodDependencyEvidence,
    CrossPeriodDependencyRequirement,
    CrossPeriodExpectedMemberSet,
)
from cadrumo.application.calculations.observations_repository import ObservationSourceKind
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.external_import_actions import import_external_filing_evidence
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId
from cadrumo.core.observed_header_fact import ObservedHeaderFact
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.applicability_modelo202 import Modelo202Modality
from cadrumo.domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.iva_compensation_annual_partition_bindings import (
    M303_COMPENSATION_RESULTADO_CASILLA as M303_RESULTADO_CASILLA,
)
from cadrumo.domain.calculations.registry.schema import RegistrySnapshot
from cadrumo.domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
    published_snapshot,
)
from cadrumo.domain.calculations.registry.tests.registry_observations import (
    registry_grounded_modelo_observation,
    registry_grounded_observations,
    revision_id_for_observation,
)
from cadrumo.domain.justificante.schema import Justificante
from cadrumo.domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from cadrumo.domain.modelos.codes import ModeloCode
from cadrumo.domain.modelos.filing_record import (
    AeatConfirmationState,
    ExternalEvidence,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordCatalogue,
    ModeloRecordStatus,
    derive_filing_record_id,
)
from cadrumo.domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue, derive_work_unit_id
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from cadrumo.tests.aeat_literal_fixtures import justificante_cotejo_url

from .....adapters.persistence.profile.tests.published_authority_support import published_authority_operation

_PROFILE_ID = "39039039-0390-4390-8390-390390390390"
_BUCKET_ID = _PROFILE_ID
_M390_YEAR = 2025
_M390_PERIOD = "0A"
_M390_FIRST_QUARTER = Period.from_year_and_code(_M390_YEAR, "1T")
#: The law-determined revision for ``(390, _M390_YEAR, _M390_PERIOD)``. The open
#: ``2010-y-siguientes`` span was split into per-year revisions, so the pinned
#: literal named a revision the modelo no longer declares. It stays a literal
#: because the work unit only ever ASSERTS it equals the resolved revision.
_M390_REVISION = "2025"
_M353_YEAR = 2026
_M353_PERIOD = "12"
_CLOCK = datetime(2026, 1, 20, 10, 0, tzinfo=UTC)
_GROUP_MEMBER_A = "A00010009"
_GROUP_MEMBER_B = "B00010082"
_GROUP_MEMBER_C = "C00010231"


def _store_ready_profile(
    *,
    bucket_id: str = _BUCKET_ID,
    profile_id: str = _PROFILE_ID,
    tax_id: str = "X0001500M",
) -> None:
    with bundled_indexed_authority().operation():
        seed_test_profile_record(
            create_user_profile_record(
                setup_state=ProfileSetupState.COMPLETE,
                profile_id=profile_id,
                facts=persona_facts_beneath(
                    (
                        UserProfileFact(path="identity.tax_id", value=tax_id),
                        UserProfileFact(path="identity.name", value="Ready"),
                        UserProfileFact(path="identity.surnames", value="Operator"),
                        UserProfileFact(path="activities.description", value="test activity"),
                    )
                ),
                created_at=_CLOCK,
                updated_at=_CLOCK,
                context=leased_profile_create_context(),
            ),
        )


@cache
def _snapshot_390() -> RegistrySnapshot:
    """Build a CALCULATION-grade snapshot from the published generation, below filing-grade admission."""
    return published_snapshot(
        "390",
        filing_year=_M390_YEAR,
        period=_M390_PERIOD,
        grade=RegistryAuthorityGrade.CALCULATION,
    )


def _m390_first_quarter_evidence(verdict: CrossPeriodCleanStateVerdict) -> CrossPeriodDependencyEvidence:
    return next(evidence for evidence in verdict.dependencies if evidence.requirement.period == _M390_FIRST_QUARTER)


def _source_values(period: str, source_casilla_ids: tuple[CasillaId, ...]) -> dict[CasillaId, Decimal]:
    period_ordinal = {"1T": 1, "2T": 2, "3T": 3, "4T": 4}[period]
    return {casilla_id: Decimal(period_ordinal * (index + 1)) for index, casilla_id in enumerate(source_casilla_ids)}


def _save_source_observation(
    repository: CalculationObservationRepository,
    *,
    period: str,
    source_values: dict[CasillaId, Decimal],
    source_kind: str = "aeat_sede_justificante",
    source_metadata: dict[str, str] | None = None,
) -> None:
    values = dict(source_values)
    values.setdefault(M303_RESULTADO_CASILLA, Decimal("1"))
    observation = registry_grounded_modelo_observation(
        modelo="303",
        filing_year=_M390_YEAR,
        period=period,
        casilla_values=values,
    )
    source_headers: tuple[ObservedHeaderFact, ...] = ()
    if ObservationSourceKind(source_kind).is_official_aeat:
        source_headers = (
            ObservedHeaderFact(
                header_key="filing.result_disposition",
                value="I",
                source_artefact_kind="submitted_file",
                source_locator=f"test:cross-period-clean-state:{period}:declaration-type",
            ),
        )
    with bundled_indexed_authority().operation() as operation:
        repository.save(
            repository.prepare_observation_envelope(
                observation,
                source_kind=source_kind,
                captured_at=_CLOCK,
                source_metadata=source_metadata,
                source_headers=source_headers,
                stamped_revision_id=revision_id_for_observation(observation),
                operation=operation,
            )
        )


@cache
def _snapshot_353() -> RegistrySnapshot:
    return published_snapshot("353", filing_year=_M353_YEAR, period=_M353_PERIOD)


@cache
def _member_fan_in_requirement() -> CrossPeriodDependencyRequirement:
    return next(
        requirement
        for requirement in cross_period_dependency_requirements(_snapshot_353())
        if requirement.requires_member_fan_in
    )


def _member_source_values(member_nif: str, source_casilla_ids: tuple[CasillaId, ...]) -> dict[CasillaId, Decimal]:
    member_ordinal = {
        _GROUP_MEMBER_A: Decimal("1"),
        _GROUP_MEMBER_B: Decimal("10"),
        _GROUP_MEMBER_C: Decimal("100"),
    }[member_nif]
    return {casilla_id: member_ordinal * Decimal(index + 1) for index, casilla_id in enumerate(source_casilla_ids)}


def _save_member_322_observation(
    repository: CalculationObservationRepository,
    *,
    member_nif: str,
    source_casilla_ids: tuple[CasillaId, ...],
    source_metadata: dict[str, str] | None = None,
) -> None:
    observation = registry_grounded_modelo_observation(
        modelo="322",
        filing_year=_M353_YEAR,
        period=_M353_PERIOD,
        casilla_values=_member_source_values(member_nif, source_casilla_ids),
    )
    with bundled_indexed_authority().operation() as operation:
        repository.save(
            repository.prepare_observation_envelope(
                observation,
                source_kind="aeat_sede_justificante",
                captured_at=_CLOCK,
                member_nif=member_nif,
                source_metadata=source_metadata,
                stamped_revision_id=revision_id_for_observation(observation),
                operation=operation,
            )
        )


def _seed_member_322_filing(
    observation_repository: CalculationObservationRepository,
    *,
    member_nif: str,
    source_casilla_ids: tuple[CasillaId, ...],
    justificante_tax_id: str | None = None,
    source_metadata: dict[str, str] | None = None,
    operation: PinnedAuthorityOperation,
) -> None:
    if source_metadata is None:
        source_metadata = {
            "aeat_register_status": "ALTA",
            "aeat_expediente_id": f"EXP-322-{_M353_YEAR}-{_M353_PERIOD}-{member_nif}",
            "authenticated_identity": member_nif,
            "aeat_justificante_csv": f"JUST322{member_nif}",
        }
    values = _member_source_values(member_nif, source_casilla_ids)
    registry_snapshot = published_snapshot(
        "322",
        filing_year=_M353_YEAR,
        period=_M353_PERIOD,
    )
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo="322",
        filing_year=_M353_YEAR,
        period=Period.from_year_and_code(_M353_YEAR, _M353_PERIOD),
        revision_id=registry_snapshot.revision.id,
    )
    work_unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=_BUCKET_ID,
        modelo="322",
        filing_year=_M353_YEAR,
        period=Period.from_year_and_code(_M353_YEAR, _M353_PERIOD),
        revision_id=registry_snapshot.revision.id,
        name=f"322-{_M353_YEAR}-{_M353_PERIOD}-{member_nif}",
        created_at=_CLOCK,
        updated_at=_CLOCK,
    )
    work_unit_repository = WorkUnitCatalogueRepository()
    work_unit_catalogue = work_unit_repository.load()
    work_unit_repository.save(
        WorkUnitCatalogue(
            work_units={**dict(work_unit_catalogue.work_units), work_unit_id: work_unit},
        ),
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values=values,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=registry_snapshot.snapshot_ref,
        state=CalculationRevisionState.PRESENTADO,
        casilla_values=values,
        observations=registry_grounded_modelo_observation(
            modelo="322",
            filing_year=_M353_YEAR,
            period=_M353_PERIOD,
            casilla_values=values,
        ).observations,
        created_at=_CLOCK,
        updated_at=_CLOCK,
        verified_at=_CLOCK,
        verified_by="aeat-import-test",
        filed_at=_CLOCK,
        filed_by="aeat-import-test",
        filing_instance_evidence=None,
        source_provenance=(),
    )
    calculation_repository = CalculationRevisionCatalogueRepository()
    calculation_catalogue = calculation_repository.load(operation=operation)
    calculation_repository.save(
        CalculationRevisionCatalogue(revisions={**dict(calculation_catalogue.revisions), revision_id: revision}),
        operation=operation,
    )

    evidence_reference_id = f"JUST322{member_nif}"
    cross_period_clean_state_persist_justificante_metadata(
        evidence_reference_id,
        modelo="322",
        period=_M353_PERIOD,
        filing_year=_M353_YEAR,
        tax_id=justificante_tax_id or member_nif,
    )
    filing_id = derive_filing_record_id(
        work_unit_id=work_unit_id,
        calculation_revision_id=revision_id,
        filed_by="aeat-import-test",
        member_nif=member_nif,
    )
    filing_repository = ModeloRecordCatalogueRepository()
    filing_catalogue = filing_repository.load(operation=operation)
    filing_repository.save(
        ModeloRecordCatalogue(
            records={
                **dict(filing_catalogue.records),
                filing_id: ModeloRecord(
                    filing_record_id=filing_id,
                    work_unit_id=work_unit_id,
                    calculation_revision_id=revision_id,
                    bucket_id=_BUCKET_ID,
                    modelo=ModeloCode("322"),
                    filing_year=_M353_YEAR,
                    period=Period.from_year_and_code(_M353_YEAR, _M353_PERIOD),
                    member_nif=member_nif,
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
            },
        ),
        operation=operation,
    )
    _save_member_322_observation(
        observation_repository,
        member_nif=member_nif,
        source_casilla_ids=source_casilla_ids,
        source_metadata=source_metadata,
    )


def cross_period_clean_state_persist_justificante_metadata(
    csv: str,
    *,
    modelo: str,
    period: str,
    filing_year: int,
    tax_id: str = "X0001500M",
    presentation_id: str | None = None,
) -> None:
    pdf_bytes = f"%PDF-1.4\n% synthetic justificante {csv}\n%%EOF\n".encode()
    source_pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    with bundled_indexed_authority().operation():
        JustificanteRepository().save(
            Justificante(
                csv=csv,
                modelo=modelo,
                period=Period.from_year_and_code(filing_year, period),
                ejercicio=str(filing_year),
                presentation_id=presentation_id,
                presented_at=_CLOCK,
                tax_id=tax_id,
                total_a_ingresar=None,
                total_a_devolver=None,
                verification_url=TypeAdapter(AnyHttpUrl).validate_python(justificante_cotejo_url(csv)),
                source_pdf_path=source_pdf_reference_path(source_pdf_sha256),
                source_pdf_sha256=source_pdf_sha256,
                parsed_at=_CLOCK,
            ),
        )


def _live_capture_filing(*, csv: str, kind: ExternalEvidenceKind) -> ModeloRecord:
    work_unit_id = hashlib.sha256(f"130:2026:1T:{csv}".encode()).hexdigest()
    revision_id = hashlib.sha256(f"rev:{csv}".encode()).hexdigest()
    filing_id = derive_filing_record_id(
        work_unit_id=work_unit_id,
        calculation_revision_id=revision_id,
        filed_by="aeat-live-capture-test",
    )
    return ModeloRecord(
        filing_record_id=filing_id,
        work_unit_id=work_unit_id,
        calculation_revision_id=revision_id,
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode("130"),
        filing_year=2026,
        period=Period.from_year_and_code(2026, "1T"),
        filed_at=_CLOCK,
        filed_by="aeat-live-capture-test",
        origin=FilingOrigin.AEAT,
        confirmation=AeatConfirmationState.CONFIRMADA,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
        status=ModeloRecordStatus.VIGENTE,
        external_evidence=ExternalEvidence(kind=kind, reference_id=csv, imported_at=_CLOCK),
    )


def _external_evidence_blockers(
    filing: ModeloRecord,
    source_kind: str,
    expected_tax_id: str | None = "X0001500M",
    source_metadata: dict[str, str] | None = None,
) -> list[CrossPeriodCleanStateBlocker]:
    return filing_external_evidence_blockers(
        filing,
        source_kind,
        JustificanteRepository(),
        expected_tax_id,
        source_metadata,
    )


def _is_justificante_evidence(evidence_kind: ExternalEvidenceKind) -> bool:
    return evidence_kind in {
        ExternalEvidenceKind.AEAT_CSV_REGISTER,
        ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
        ExternalEvidenceKind.AEAT_LIVE_CAPTURE,
    }


def _source_casilla_ids_by_period() -> dict[str, set[CasillaId]]:
    source_casilla_ids_by_period: dict[str, set[CasillaId]] = {}
    for requirement in cross_period_dependency_requirements(_snapshot_390()):
        source_casilla_ids_by_period.setdefault(
            requirement.period.registry_token,
            set(),
        ).update(requirement.source_casilla_ids)
    return source_casilla_ids_by_period


def _create_source_303_work_unit(period: str, *, operation: PinnedAuthorityOperation) -> WorkUnit:
    registry_snapshot = operation.snapshot(
        "303",
        filing_year=_M390_YEAR,
        period=period,
    )
    return create_work_unit(
        bucket_id=_BUCKET_ID,
        modelo="303",
        filing_year=_M390_YEAR,
        period=Period.from_year_and_code(_M390_YEAR, period),
        revision_id=registry_snapshot.revision.id,
        clock=_CLOCK,
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(),
            bucket_event_repository=BucketEventHistoryRepository(),
        ),
        operation=operation,
    )


def _persist_source_justificante_if_needed(
    *,
    period: str,
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
    omitted: bool,
) -> None:
    if _is_justificante_evidence(evidence_kind) and not omitted:
        cross_period_clean_state_persist_justificante_metadata(
            evidence_reference_id, modelo="303", period=period, filing_year=_M390_YEAR
        )


def _seed_source_period_filing(
    *,
    observation_repository: CalculationObservationRepository,
    work_unit: WorkUnit,
    values: dict[CasillaId, Decimal],
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
    omitted: bool,
    operation: PinnedAuthorityOperation,
) -> None:
    if _is_justificante_evidence(evidence_kind) and omitted:
        _seed_source_filing_record_without_import_flow(
            work_unit=work_unit,
            casilla_values=values,
            evidence_kind=evidence_kind,
            evidence_reference_id=evidence_reference_id,
            operation=operation,
        )
        return
    values, source_headers = modelo_303_filed_disposition(values, source_locator=evidence_reference_id)
    import_external_filing_evidence(
        work_unit_id=work_unit.work_unit_id,
        casilla_values=values,
        evidence_kind=evidence_kind,
        evidence_reference_id=evidence_reference_id,
        source_headers=source_headers,
        actor="aeat-import-test",
        expected_tax_id="X0001500M",
        # The M303 source quarters carry operator-selected filing facts
        # the import path cannot infer from casilla values, so they are
        # supplied explicitly rather than defaulted.
        filing_instance_evidence=general_m303_filing_evidence(
            work_unit.period,
            reference=evidence_reference_id,
            operation=operation,
        ),
        observation_repository=observation_repository,
        clock=_CLOCK,
        operation=operation,
    )


def _source_observation_metadata(
    *,
    period: str,
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
    omitted: bool,
    source_kind_by_period: dict[str, str],
    source_metadata_by_period: dict[str, dict[str, str] | None],
    work_unit: WorkUnit,
) -> tuple[str, dict[str, str] | None]:
    default_source_metadata = {
        "aeat_register_status": "ALTA",
        "aeat_expediente_id": f"EXP-303-{_M390_YEAR}-{period}",
        "authenticated_identity": "X0001500M",
    }
    if _is_justificante_evidence(evidence_kind) and not omitted:
        default_source_metadata["aeat_justificante_csv"] = evidence_reference_id

    # A csv-register import persists its OWN observation carrying the
    # register identity: source kind, the evidence reference, and the id of
    # the filing record it just created. The save below replaces that
    # observation on the same key, so unless it reproduces that identity
    # the clean-state check compares the filing against an observation
    # claiming to be a justificante and reports a mismatch against the very
    # import that _produced it. Only the DEFAULTS are filled here; an
    # explicit per-period source kind or metadata still wins.
    default_source_kind = source_kind_by_period.get(period, "aeat_sede_justificante")
    if evidence_kind is ExternalEvidenceKind.AEAT_CSV_REGISTER and not omitted and period not in source_kind_by_period:
        default_source_kind = ObservationSourceKind.AEAT_CSV_REGISTER.value
        default_source_metadata["external_evidence_reference_id"] = evidence_reference_id
        # VIGENTE only: a work unit can own several records because an
        # amended filing supersedes rather than replaces, and superseded
        # records are retained for audit. The checker compares against the
        # record it resolved as current, so an unfiltered first-match would
        # disagree with it intermittently, by dictionary order -- the worst
        # shape, because it reads as flake and invites a retry.
        imported_record = next(
            (
                record
                for record in ModeloRecordCatalogueRepository()
                .load(operation=published_authority_operation())
                .records.values()
                if record.work_unit_id == work_unit.work_unit_id and record.status is ModeloRecordStatus.VIGENTE
            ),
            None,
        )
        if imported_record is not None:
            default_source_metadata["filing_record_id"] = imported_record.filing_record_id
    return default_source_kind, source_metadata_by_period.get(period, default_source_metadata)


def _seed_official_303_source_period(
    observation_repository: CalculationObservationRepository,
    *,
    period: str,
    source_casilla_ids: tuple[CasillaId, ...],
    evidence_kind_by_period: dict[str, ExternalEvidenceKind],
    omit_justificante_metadata_periods: set[str],
    source_kind_by_period: dict[str, str],
    source_metadata_by_period: dict[str, dict[str, str] | None],
    extra_values_by_period: dict[str, dict[CasillaId, Decimal]],
    operation: PinnedAuthorityOperation,
) -> None:
    evidence_kind = evidence_kind_by_period.get(period, ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF)
    evidence_reference_id = f"JUST0000{period}"
    omitted = period in omit_justificante_metadata_periods
    _persist_source_justificante_if_needed(
        period=period,
        evidence_kind=evidence_kind,
        evidence_reference_id=evidence_reference_id,
        omitted=omitted,
    )
    work_unit = _create_source_303_work_unit(period, operation=operation)
    values = {**_source_values(period, source_casilla_ids), **extra_values_by_period.get(period, {})}
    _seed_source_period_filing(
        observation_repository=observation_repository,
        work_unit=work_unit,
        values=values,
        evidence_kind=evidence_kind,
        evidence_reference_id=evidence_reference_id,
        omitted=omitted,
        operation=operation,
    )
    default_source_kind, source_metadata = _source_observation_metadata(
        period=period,
        evidence_kind=evidence_kind,
        evidence_reference_id=evidence_reference_id,
        omitted=omitted,
        source_kind_by_period=source_kind_by_period,
        source_metadata_by_period=source_metadata_by_period,
        work_unit=work_unit,
    )
    _save_source_observation(
        observation_repository,
        period=period,
        source_values=values,
        source_kind=default_source_kind,
        source_metadata=source_metadata,
    )


def _seed_official_303_source_filings(
    *,
    observation_repository: CalculationObservationRepository,
    evidence_kind_by_period: dict[str, ExternalEvidenceKind] | None = None,
    omit_justificante_metadata_periods: set[str] | None = None,
    source_kind_by_period: dict[str, str] | None = None,
    source_metadata_by_period: dict[str, dict[str, str] | None] | None = None,
    extra_values_by_period: dict[str, dict[CasillaId, Decimal]] | None = None,
) -> None:
    """Seed one filed M303 per quarter the annual 390 depends on.

    ``extra_values_by_period`` adds filed casillas beyond the cross-period
    requirement, for a dependent calculation that reads more of each quarter.
    """
    _store_ready_profile()
    evidence_kind_by_period = evidence_kind_by_period or {}
    omit_justificante_metadata_periods = omit_justificante_metadata_periods or set()
    source_kind_by_period = source_kind_by_period or {}
    source_metadata_by_period = source_metadata_by_period or {}
    with bundled_indexed_authority().operation() as operation:
        for period, source_casilla_ids in sorted(_source_casilla_ids_by_period().items()):
            _seed_official_303_source_period(
                observation_repository,
                period=period,
                source_casilla_ids=tuple(sorted(source_casilla_ids)),
                evidence_kind_by_period=evidence_kind_by_period,
                omit_justificante_metadata_periods=omit_justificante_metadata_periods,
                source_kind_by_period=source_kind_by_period,
                source_metadata_by_period=source_metadata_by_period,
                extra_values_by_period=extra_values_by_period or {},
                operation=operation,
            )


def _seed_source_filing_record_without_import_flow(
    *,
    work_unit: WorkUnit,
    casilla_values: dict[CasillaId, Decimal],
    evidence_kind: ExternalEvidenceKind,
    evidence_reference_id: str,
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
    revision = CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=work_unit.work_unit_id,
        registry_snapshot_ref=published_snapshot(
            str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ).snapshot_ref,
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
    )
    calculation_repository = CalculationRevisionCatalogueRepository()
    calculation_catalogue = calculation_repository.load(operation=operation)
    calculation_repository.save(
        CalculationRevisionCatalogue(revisions={**dict(calculation_catalogue.revisions), revision_id: revision}),
        operation=operation,
    )

    filing_id = derive_filing_record_id(
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=revision_id,
        filed_by="aeat-import-test",
    )
    filing_repository = ModeloRecordCatalogueRepository()
    filing_catalogue = filing_repository.load(operation=operation)
    filing_repository.save(
        ModeloRecordCatalogue(
            records={
                **dict(filing_catalogue.records),
                filing_id: ModeloRecord(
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
            },
        ),
        operation=operation,
    )


def _evaluate_clean_state(
    snapshot: RegistrySnapshot,
    *,
    observation_repository: CalculationObservationRepository | None = None,
    filing_repository: ModeloRecordCatalogueRepository | None = None,
    calculation_repository: CalculationRevisionCatalogueRepository | None = None,
    verification_repository: VerificationReportCatalogueRepository | None = None,
    bucket_id: str = _BUCKET_ID,
    taxpayer_tax_id: str | None = "X0001500M",
    expected_member_sets: Iterable[CrossPeriodExpectedMemberSet] = (),
    activity_start_date: date | None = None,
    modelo_202_modality: Modelo202Modality | None = None,
    taxpayer_files_economic_activity: bool | None = None,
    not_applicable_source_modelos: frozenset[str] | None = None,
    zero_value_previous_filing_binding_ids: frozenset[str] | None = None,
) -> CrossPeriodCleanStateVerdict:
    with bundled_indexed_authority().operation() as operation:
        return evaluate_cross_period_clean_state(
            snapshot,
            operation=operation,
            bucket_id=bucket_id,
            observation_repository=observation_repository
            if observation_repository is not None
            else CalculationObservationRepository(),
            filing_repository=filing_repository if filing_repository is not None else ModeloRecordCatalogueRepository(),
            calculation_repository=calculation_repository
            if calculation_repository is not None
            else CalculationRevisionCatalogueRepository(),
            verification_repository=verification_repository
            if verification_repository is not None
            else VerificationReportCatalogueRepository(),
            justificante_repository=JustificanteRepository(),
            taxpayer_tax_id=taxpayer_tax_id,
            expected_member_sets=expected_member_sets,
            activity_start_date=activity_start_date,
            modelo_202_modality=modelo_202_modality,
            taxpayer_files_economic_activity=taxpayer_files_economic_activity,
            not_applicable_source_modelos=not_applicable_source_modelos,
            zero_value_previous_filing_binding_ids=zero_value_previous_filing_binding_ids,
        )


BUCKET_ID = _BUCKET_ID
CLOCK = _CLOCK
GROUP_MEMBER_A = _GROUP_MEMBER_A
GROUP_MEMBER_B = _GROUP_MEMBER_B
GROUP_MEMBER_C = _GROUP_MEMBER_C
M353_PERIOD = _M353_PERIOD
M353_YEAR = _M353_YEAR
M390_PERIOD = _M390_PERIOD
M390_REVISION = _M390_REVISION
M390_YEAR = _M390_YEAR
evaluate_clean_state = _evaluate_clean_state
external_evidence_blockers = _external_evidence_blockers
live_capture_filing = _live_capture_filing
m390_first_quarter_evidence = _m390_first_quarter_evidence
member_fan_in_requirement = _member_fan_in_requirement
persist_justificante_metadata = cross_period_clean_state_persist_justificante_metadata
save_member_322_observation = _save_member_322_observation
seed_member_322_filing = _seed_member_322_filing
seed_official_303_source_filings = _seed_official_303_source_filings
snapshot_353 = _snapshot_353
snapshot_390 = _snapshot_390
store_ready_profile = _store_ready_profile
