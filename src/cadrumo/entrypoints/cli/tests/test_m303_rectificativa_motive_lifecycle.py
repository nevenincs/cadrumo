"""Real authority and encrypted-persistence proofs for M303 rectificativa motive state."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.governed_fact_boundary import authority_context
from cadrumo.domain.deadlines.models import IVARegime
from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue
from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ....adapters.persistence.profile.catalogue_creation import build_catalogue_lifecycle_ports
from ....adapters.persistence.profile.justificante import JustificanteRepository
from ....adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ....adapters.persistence.profile.modelos_filing import ModeloRecordCatalogueRepository
from ....adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from ....adapters.persistence.storage.tests.profile_capsule_runtime import (
    open_test_profile_session,
    seed_test_profile_record,
)
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.calculations.tests.filing_evidence import general_m303_filing_evidence_from_regimen_snapshot
from ....application.cli_exception_preconditions import nested_terminal_precondition_verdict
from ....application.filing.export_producer import m303_rectificativa_motive_producer_values
from ....application.filing.producer_snapshot import (
    AmendmentEvidence,
    FilingElectionFacts,
    FilingProducerSnapshotError,
    Modelo111ProfileFacts,
    PresenterIdentity,
    TaxpayerIdentityFacts,
    build_filing_producer_snapshot,
)
from ....application.modelo.action_errors import AmendmentM303RectificativaMotiveError
from ....application.modelo.amendment_actions import amend_modelo_revision
from ....application.modelo.export import export_modelo_revision
from ....application.modelo.export_amendment_evidence import resolve_persisted_amendment_export_evidence
from ....application.modelo.export_contracts import ModeloExportCommand
from ....application.user_profile.access_errors import ProfileAccessRefusedError
from ....core.field_origin import FieldOrigin
from ....core.filing_producer_key import FilingProducerKey
from ....core.modelo import Modelo
from ....core.operator_action_enums import NoRecoveryOutcome
from ....core.payment_election import PaymentElection
from ....core.period import Period
from ....core.prior_domiciliation_election import PriorDomiciliationElection
from ....core.refund_election import RefundElection
from ....core.result_disposition import ResultDisposition
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.m303_orden_projection_models import M303RegimenSimplificadoSnapshot
from ....domain.calculations.registry.m303_orden_resolution import m303_annual_orden_snapshot_from_projection
from ....domain.calculations.registry.m303_schema_vocabulary import (
    m303_regime_composition_simplified_scope,
)
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.published_authority import PublishedGovernedFactSource, published_snapshot
from ....domain.deadlines.models import TaxpayerProfile
from ....domain.iva.regimen_simplificado_rows import M303RegimenSimplificadoScopeDecision
from ....domain.justificante.schema import Justificante
from ....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ....domain.modelos.calculation_revision_aggregate import (
    CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY,
    CalculationRevisionAggregateContext,
)
from ....domain.modelos.calculation_revision_amendment import (
    CalculationRevisionAmendmentIdentity,
    M303RectificativaMotive,
    m303_rectificativa_motive_is_applicable,
    m303_rectificativa_record_design_from_snapshot,
)
from ....domain.modelos.errors import ModeloExportError, ModeloValidationError
from ....domain.modelos.filing_record import (
    AeatConfirmationState,
    ExternalEvidence,
    ExternalEvidenceKind,
    FilingDeclarationKind,
    FilingOrigin,
    ModeloRecord,
    ModeloRecordCatalogue,
    derive_filing_record_id,
)
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ....domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from ....tests.aeat_literal_fixtures import SEDE_ROOT_URL_FIXTURE
from ...adapter_composition_ports import build_invoice_lifecycle_ports, build_modelo_export_ports
from ...adapter_composition_work_ports import build_amendment_action_ports
from ...calculation_revision_composition import bind_calculation_revision_persistence_from_profile
from ...ledger_action_composition import compose_ledger_action_ports
from .cli_runner import invoke_cached_cli

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET_ID = "0479178a-6678-4c43-8b7d-46fba6483f11"  # was 'm303-rectificativa-motive'
_TAX_ID = "X0001500M"
_CSV = "S92RECTIFICA2025"
_RECEIPT = "1234567890123"
_NOW = datetime(2026, 8, 14, 8, 0, 0, tzinfo=UTC)


@lru_cache(maxsize=1)
def _snapshot() -> RegistrySnapshot:
    return published_snapshot(Modelo("303").value, filing_year=2025, period="1T")


@lru_cache(maxsize=1)
def _filing_evidence(*, operation: PinnedAuthorityOperation):
    snapshot = _snapshot()
    record_design = m303_rectificativa_record_design_from_snapshot(snapshot, operation=operation)
    assert record_design is not None
    projection = snapshot.supplementary_ordenes[Modelo("303")].require_projection(
        ejercicio=2025,
        registry_revision_id=snapshot.revision.id,
    )
    scope = M303RegimenSimplificadoScopeDecision(
        scope=m303_regime_composition_simplified_scope("general", authority=PublishedGovernedFactSource()),
    )
    regimen_snapshot = M303RegimenSimplificadoSnapshot(
        filing_year=2025,
        registry_revision_id=snapshot.revision.id,
        scope_decision=scope,
        orden=m303_annual_orden_snapshot_from_projection(projection),
        record_design=record_design,
    )
    return general_m303_filing_evidence_from_regimen_snapshot(
        Period.from_year_and_code(2025, "1T"),
        reference="test:s92:general-scope",
        regimen_snapshot=regimen_snapshot,
        operation=operation,
    )


def _authorities(
    *, motive: M303RectificativaMotive = M303RectificativaMotive.RECTIFICACIONES, operation: PinnedAuthorityOperation
):
    period = Period.from_year_and_code(2025, "1T")
    snapshot = _snapshot()
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo=Modelo("303").value,
        filing_year=2025,
        period=period,
        revision_id=snapshot.revision.id,
    )
    work_unit = WorkUnit(
        work_unit_id=work_unit_id,
        bucket_id=_BUCKET_ID,
        modelo=Modelo("303"),
        filing_year=2025,
        period=period,
        revision_id=snapshot.revision.id,
        name="M303 S92",
        created_at=_NOW,
        updated_at=_NOW,
    )
    evidence = _filing_evidence(operation=operation)
    baseline_revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=evidence,
        source_provenance=(),
    )
    baseline_revision = CalculationRevision(
        calculation_revision_id=baseline_revision_id,
        work_unit_id=work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo=work_unit.modelo,
            revision_id=work_unit.revision_id,
            modelo_year=work_unit.filing_year,
            period=work_unit.period.registry_token,
        ),
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=evidence,
        created_at=_NOW,
        updated_at=_NOW,
        source_provenance=(),
    )
    filing_record_id = derive_filing_record_id(
        work_unit_id=work_unit_id,
        calculation_revision_id=baseline_revision_id,
        filed_by="aeat-import",
    )
    target = ModeloRecord(
        filing_record_id=filing_record_id,
        work_unit_id=work_unit_id,
        calculation_revision_id=baseline_revision_id,
        bucket_id=_BUCKET_ID,
        modelo=Modelo("303"),
        filing_year=2025,
        period=period,
        filed_at=_NOW,
        filed_by="aeat-import",
        origin=FilingOrigin.AEAT,
        confirmation=AeatConfirmationState.CONFIRMADA,
        declaration_kind=FilingDeclarationKind.ORIGINAL,
        external_evidence=ExternalEvidence(
            kind=ExternalEvidenceKind.AEAT_JUSTIFICANTE_PDF,
            reference_id=_CSV,
            imported_at=_NOW,
        ),
    )
    receipt = Justificante(
        csv=_CSV,
        modelo=Modelo("303").value,
        ejercicio="2025",
        period=period,
        presentation_id=_RECEIPT,
        presented_at=_NOW,
        tax_id=_TAX_ID,
        verification_url=SEDE_ROOT_URL_FIXTURE,
        source_pdf_path=Path("sha256/s92-justificante.pdf"),
        source_pdf_sha256="a" * 64,
        parsed_at=_NOW,
    )
    work_units = build_work_unit_catalogue((work_unit,))
    filing_records = ModeloRecordCatalogue(records={target.filing_record_id: target})
    context = CalculationRevisionAggregateContext(
        work_units=work_units,
        filing_records=filing_records,
        justificantes=(receipt,),
        registry_snapshots={work_unit_id: snapshot},
        expected_taxpayer_tax_id=_TAX_ID,
    )
    identity = CalculationRevisionAmendmentIdentity(
        kind=FilingDeclarationKind.RECTIFICATIVA,
        amends_filing_record_id=target.filing_record_id,
        m303_rectificativa_motive=motive,
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values={},
        filing_instance_evidence=evidence,
        amendment_identity=identity,
        source_provenance=(),
    )
    revision = CalculationRevision.model_validate(
        {
            "calculation_revision_id": revision_id,
            "work_unit_id": work_unit_id,
            "registry_snapshot_ref": snapshot.snapshot_ref,
            "state": CalculationRevisionState.BORRADOR,
            "input_values_by_casilla_id": {},
            "binding_overrides": {},
            "casilla_values": {},
            "source_provenance": (),
            "filing_instance_evidence": evidence,
            "created_at": _NOW,
            "updated_at": _NOW,
            "amendment_identity": identity,
            "amendment_reason": "operator explanation only",
        },
        context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context}),
    )
    return work_unit, baseline_revision, target, receipt, context, revision


def _profile() -> TaxpayerProfile:
    return TaxpayerProfile(
        tax_id=_TAX_ID,
        iva_regime=IVARegime("GENERAL"),
        activity_start_date=date(2000, 1, 1),
        has_employees=False,
        pays_rent_with_retencion=False,
        does_intracomunitario=False,
        bienes_extranjero_above_threshold=False,
    )


def test_identifier_refuses_invalid_syntax_and_every_identity_axis_diverges(
    *, operation: PinnedAuthorityOperation
) -> None:
    _, _, target, _, _, revision = _authorities(operation=operation)
    with pytest.raises(ValidationError):
        CalculationRevisionAmendmentIdentity(
            kind=FilingDeclarationKind.RECTIFICATIVA,
            amends_filing_record_id=target.filing_record_id,
            m303_rectificativa_motive="other",  # type: ignore[arg-type]
        )
    identities = (
        revision.amendment_identity,
        CalculationRevisionAmendmentIdentity(
            kind=FilingDeclarationKind.RECTIFICATIVA,
            amends_filing_record_id=target.filing_record_id,
            m303_rectificativa_motive=M303RectificativaMotive.DISCREPANCIA_CRITERIO_ADMINISTRATIVO,
        ),
        CalculationRevisionAmendmentIdentity(
            kind=FilingDeclarationKind.COMPLEMENTARIA,
            amends_filing_record_id=target.filing_record_id,
            m303_rectificativa_motive=None,
        ),
        CalculationRevisionAmendmentIdentity(
            kind=FilingDeclarationKind.RECTIFICATIVA,
            amends_filing_record_id="f" * 64,
            m303_rectificativa_motive=M303RectificativaMotive.RECTIFICACIONES,
        ),
    )
    revision_ids = {
        derive_calculation_revision_id(
            work_unit_id=revision.work_unit_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            filing_instance_evidence=revision.filing_instance_evidence,
            amendment_identity=identity,
            source_provenance=(),
        )
        for identity in identities
    }
    assert len(revision_ids) == 4


def test_context_free_missing_and_cross_context_rectificativa_refuse(*, operation: PinnedAuthorityOperation) -> None:
    _, _, target, _, context, revision = _authorities(operation=operation)
    payload = revision.model_dump(mode="python")
    with pytest.raises(ValidationError, match="context-bound aggregate"):
        CalculationRevision.model_validate(payload)
    # The aggregate alone is not enough: its checks read the authority the decode context names.
    with pytest.raises(ValidationError, match="context-bound aggregate"):
        CalculationRevision.model_validate(payload, context={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context})

    amendment_identity = revision.amendment_identity
    assert amendment_identity is not None
    missing_motive = amendment_identity.model_copy(update={"m303_rectificativa_motive": None})
    missing_payload = {
        **payload,
        "amendment_identity": missing_motive,
        "amendment_reason": "rectificaciones",
        "calculation_revision_id": derive_calculation_revision_id(
            work_unit_id=revision.work_unit_id,
            input_values_by_casilla_id={},
            binding_overrides={},
            casilla_values={},
            filing_instance_evidence=revision.filing_instance_evidence,
            amendment_identity=missing_motive,
            source_provenance=(),
        ),
    }
    with pytest.raises(ValidationError, match="requires exactly one persisted motive"):
        CalculationRevision.model_validate(
            missing_payload,
            context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context}),
        )

    wrong_period_target = target.model_copy(update={"period": Period.from_year_and_code(2025, "2T")})
    cross_context = context.model_copy(
        update={"filing_records": ModeloRecordCatalogue(records={target.filing_record_id: wrong_period_target})}
    )
    with pytest.raises(ValidationError, match="crosses its WorkUnit filing coordinate"):
        CalculationRevision.model_validate(
            payload,
            context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: cross_context}),
        )


def test_every_persisted_target_and_justificante_join_refusal_is_biting(*, operation: PinnedAuthorityOperation) -> None:
    work_unit, _, target, receipt, context, revision = _authorities(operation=operation)
    payload = revision.model_dump(mode="python")
    empty_records = ModeloRecordCatalogue(records={})
    with pytest.raises(ValidationError, match="pendiente filing record must not carry external evidence"):
        ModeloRecord.model_validate(
            {
                **target.model_dump(mode="python"),
                "origin": FilingOrigin.LOCAL,
                "confirmation": AeatConfirmationState.PENDIENTE,
            },
        )
    with pytest.raises(ValidationError, match="confirmed filing record must carry external evidence"):
        ModeloRecord.model_validate({**target.model_dump(mode="python"), "external_evidence": None})
    variants = (
        (
            context.model_copy(update={"work_units": build_work_unit_catalogue(())}),
            "no authoritative parent WorkUnit",
        ),
        (
            context.model_copy(update={"registry_snapshots": {}}),
            "lacks exact registry snapshot context",
        ),
        (
            context.model_copy(update={"filing_records": empty_records}),
            "filing target does not resolve",
        ),
        (context.model_copy(update={"justificantes": ()}), "exactly one justificante"),
        (context.model_copy(update={"justificantes": (receipt, receipt)}), "exactly one justificante"),
        (
            context.model_copy(update={"expected_taxpayer_tax_id": None}),
            "requires the authoritative taxpayer tax id",
        ),
        (
            context.model_copy(update={"justificantes": (receipt.model_copy(update={"tax_id": "12345678Z"}),)}),
            "disagrees with the taxpayer or filing coordinate",
        ),
        (
            context.model_copy(update={"justificantes": (receipt.model_copy(update={"modelo": "130"}),)}),
            "disagrees with the taxpayer or filing coordinate",
        ),
        (
            context.model_copy(update={"justificantes": (receipt.model_copy(update={"ejercicio": "2024"}),)}),
            "disagrees with the taxpayer or filing coordinate",
        ),
        (
            context.model_copy(
                update={
                    "justificantes": (receipt.model_copy(update={"period": Period.from_year_and_code(2025, "2T")}),)
                }
            ),
            "disagrees with the taxpayer or filing coordinate",
        ),
        (
            context.model_copy(update={"justificantes": (receipt.model_copy(update={"presentation_id": None}),)}),
            "requires the original AEAT receipt number",
        ),
    )
    assert work_unit.modelo == Modelo("303").value
    for variant, message in variants:
        with pytest.raises(ValidationError, match=message) as refused:
            CalculationRevision.model_validate(
                payload,
                context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: variant}),
            )
        verdict = nested_terminal_precondition_verdict(refused.value)
        assert verdict is not None, message
        assert verdict.action is None, message
        assert verdict.no_recovery_outcome is NoRecoveryOutcome.TERMINAL, message


def test_encrypted_persistence_reloads_and_revalidates_joined_authority(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    work_unit, baseline_revision, target, receipt, context, revision = _authorities(operation=operation)
    assert work_unit.modelo == Modelo("303").value
    assert work_unit.modelo == Modelo("303")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label="S92") as runtime:
        objects = runtime.repository
        work_repo = WorkUnitCatalogueRepository(objects=objects)
        filing_repo = ModeloRecordCatalogueRepository(objects=objects)
        justificante_repo = JustificanteRepository(objects=objects)
        calculation_repo = CalculationRevisionCatalogueRepository(
            objects=objects,
            m303_rectificativa_taxpayer_tax_id=_TAX_ID,
        )
        work_repo.save(build_work_unit_catalogue((work_unit,)))
        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        justificante_repo.save(receipt)
        calculation_repo.save(
            CalculationRevisionCatalogue.model_validate(
                {
                    "revisions": {
                        baseline_revision.calculation_revision_id: baseline_revision,
                        revision.calculation_revision_id: revision,
                    }
                },
                context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context}),
            ),
            operation=operation,
        )
        loaded = calculation_repo.load(operation=operation).get(revision.calculation_revision_id)
        assert loaded is not None
        assert loaded.amendment_identity == revision.amendment_identity

        wrong_target = target.model_copy(update={"period": Period.from_year_and_code(2025, "2T")})
        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: wrong_target}), operation=operation)
        with pytest.raises(CalculationRevisionPersistenceError, match="payload is invalid") as crossed:
            calculation_repo.load(operation=operation)
        assert crossed.value.context == {"reason": "invalid_payload"}

        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        without_taxpayer_authority = CalculationRevisionCatalogueRepository(objects=objects)
        with pytest.raises(CalculationRevisionPersistenceError, match="payload is invalid"):
            without_taxpayer_authority.load(operation=operation)


def _taxpayer_profile_record(*, operation: PinnedAuthorityOperation, tax_id: str) -> UserProfileRecord:
    return create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=_BUCKET_ID,
        setup_state=ProfileSetupState.INCOMPLETE,
        facts=(
            UserProfileFact(path="identity.tax_id", value=tax_id),
            UserProfileFact(path="identity.name", value="Synthetic"),
            UserProfileFact(path="identity.surnames", value="Taxpayer"),
            UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"),
        ),
    )


def test_ledger_action_composition_revalidates_persisted_identity_from_profile(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """The ledger bundle binds the profile tax ID independently of the bucket UUID."""
    work_unit, baseline_revision, target, receipt, context, revision = _authorities(operation=operation)
    assert _BUCKET_ID != _TAX_ID

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as runtime:
        seed_test_profile_record(_taxpayer_profile_record(operation=operation, tax_id=_TAX_ID))
        work_repository = WorkUnitCatalogueRepository(objects=runtime.repository)
        filing_repository = ModeloRecordCatalogueRepository(objects=runtime.repository)
        justificante_repository = JustificanteRepository(objects=runtime.repository)
        work_repository.save(build_work_unit_catalogue((work_unit,)))
        filing_repository.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        justificante_repository.save(receipt)

        with open_test_profile_session(_BUCKET_ID):
            ports = compose_ledger_action_ports(bucket_id=_BUCKET_ID, operation=operation)
            assert ports.operation is operation
            assert ports.calculation_repository.bucket_id == _BUCKET_ID
            ports.calculation_repository.save(
                CalculationRevisionCatalogue.model_validate(
                    {
                        "revisions": {
                            baseline_revision.calculation_revision_id: baseline_revision,
                            revision.calculation_revision_id: revision,
                        }
                    },
                    context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context}),
                ),
                operation=operation,
            )
            loaded = ports.calculation_repository.load(operation=operation).get(revision.calculation_revision_id)
            assert loaded is not None
            assert loaded.amendment_identity == revision.amendment_identity

        seed_test_profile_record(_taxpayer_profile_record(operation=operation, tax_id="12345678Z"))
        with open_test_profile_session(_BUCKET_ID):
            mismatched_ports = compose_ledger_action_ports(bucket_id=_BUCKET_ID, operation=operation)
            with pytest.raises(CalculationRevisionPersistenceError, match="payload is invalid"):
                mismatched_ports.calculation_repository.load(operation=operation)


def test_invoice_lifecycle_scan_reads_a_sealed_rectificativa_only_with_the_profile_tax_id(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """The invoice guard scans every stored revision, and a rectificativa decodes only against its taxpayer."""
    work_unit, baseline_revision, target, receipt, context, revision = _authorities(operation=operation)

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as runtime:
        seed_test_profile_record(_taxpayer_profile_record(operation=operation, tax_id=_TAX_ID))
        WorkUnitCatalogueRepository(objects=runtime.repository).save(build_work_unit_catalogue((work_unit,)))
        ModeloRecordCatalogueRepository(objects=runtime.repository).save(
            ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation
        )
        JustificanteRepository(objects=runtime.repository).save(receipt)
        CalculationRevisionCatalogueRepository(
            objects=runtime.repository, m303_rectificativa_taxpayer_tax_id=_TAX_ID
        ).save(
            CalculationRevisionCatalogue.model_validate(
                {
                    "revisions": {
                        baseline_revision.calculation_revision_id: baseline_revision,
                        revision.calculation_revision_id: revision,
                    }
                },
                context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context}),
            ),
            operation=operation,
        )

        with open_test_profile_session(_BUCKET_ID):
            without_identity = build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation)
            with pytest.raises(CalculationRevisionPersistenceError, match="payload is invalid"):
                without_identity.sealed_revisions.sealed_revisions()

            # Both stored revisions are drafts, so none is cited: what is proven is that the scan
            # decodes the catalogue holding the rectificativa instead of refusing it.
            assert (
                build_invoice_lifecycle_ports(
                    bucket_id=_BUCKET_ID, operation=operation
                ).sealed_revisions.sealed_revisions()
                == ()
            )

        seed_test_profile_record(_taxpayer_profile_record(operation=operation, tax_id="12345678Z"))
        with open_test_profile_session(_BUCKET_ID):
            mismatched = build_invoice_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation)
            with pytest.raises(CalculationRevisionPersistenceError, match="payload is invalid"):
                mismatched.sealed_revisions.sealed_revisions()


def test_calculation_binding_refuses_profile_record_from_another_bucket(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    wrong_profile = _taxpayer_profile_record(operation=operation, tax_id=_TAX_ID).model_copy(
        update={"profile_id": "0479178a-6678-4c43-8b7d-46fba6483f12"}
    )
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as runtime,
        pytest.raises(ProfileAccessRefusedError) as refused,
    ):
        bind_calculation_revision_persistence_from_profile(
            bucket_id=_BUCKET_ID,
            objects=runtime.repository,
            operation=operation,
            profile_record=wrong_profile,
        )
    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH


def test_explicit_unbound_persistence_binding_does_not_resolve_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ... import calculation_revision_composition

    def fail_if_profile_is_resolved(**_kwargs: object) -> None:
        pytest.fail("an unbound advisory read must not select or resolve a profile")

    monkeypatch.setattr(calculation_revision_composition, "resolve_export_identity", fail_if_profile_is_resolved)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as runtime:
        binding = bind_calculation_revision_persistence_from_profile(
            bucket_id=_BUCKET_ID,
            objects=runtime.repository,
            operation=None,
        )

    assert binding.bucket_id == _BUCKET_ID
    assert binding.objects is runtime.repository
    assert binding.operation is None
    assert binding.taxpayer_tax_id is None


def test_public_amend_service_refuses_missing_motive_before_identity_with_real_persistence(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """Free text and a rectificativa kind cannot default the content-addressed motive."""
    work_unit, baseline_revision, target, receipt, _, _ = _authorities(operation=operation)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label="S92 service") as runtime:
        objects = runtime.repository
        work_repo = WorkUnitCatalogueRepository(objects=objects)
        filing_repo = ModeloRecordCatalogueRepository(objects=objects)
        justificante_repo = JustificanteRepository(objects=objects)
        calculation_repo = CalculationRevisionCatalogueRepository(
            objects=objects,
            m303_rectificativa_taxpayer_tax_id=_TAX_ID,
        )
        work_repo.save(build_work_unit_catalogue((work_unit,)))
        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        justificante_repo.save(receipt)
        calculation_repo.save(
            CalculationRevisionCatalogue(revisions={baseline_revision.calculation_revision_id: baseline_revision}),
            operation=operation,
        )

        with pytest.raises(AmendmentM303RectificativaMotiveError), bundled_indexed_authority().operation() as operation:
            amend_modelo_revision(
                from_filing_record_id=target.filing_record_id,
                overrides={},
                amendment_kind=FilingDeclarationKind.RECTIFICATIVA,
                m303_rectificativa_motive=None,
                reason="rectificaciones and a lower result are only operator prose",
                actor="operator",
                ports=replace(
                    build_amendment_action_ports(bucket_id=_BUCKET_ID, operation=operation),
                    work_unit_repository=work_repo,
                    calculation_repository=calculation_repo,
                    filing_repository=filing_repo,
                    justificante_repository=justificante_repo,
                ),
                operation=operation,
            )


@pytest.mark.parametrize(
    ("filing_year", "period", "expected_revision_id"),
    (
        (2023, "1T", None),
        (2024, "2T", None),
        (2024, "3T", "2024-desde-09-y-3t"),
        (2025, "1T", "2025"),
        (2026, "1T", "2026-hasta-01-y-1t"),
        (2026, "2T", "2026-y-siguientes"),
    ),
)
def test_motive_capability_is_selected_only_from_exact_registry_evidence(
    filing_year: int,
    period: str,
    expected_revision_id: str | None,
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot = published_snapshot(Modelo("303").value, filing_year=filing_year, period=period)
    record_design = m303_rectificativa_record_design_from_snapshot(snapshot, operation=operation)
    if expected_revision_id is None:
        assert record_design is None
        return
    assert snapshot.revision.id == expected_revision_id
    assert record_design is not None
    assert m303_rectificativa_motive_is_applicable(
        registry_revision_id=snapshot.revision.id,
        record_design=record_design,
        operation=operation,
    )


@pytest.mark.parametrize(
    ("field", "replacement"),
    (
        ("id", "aeat-dr-303-future"),
        ("sha256", "f" * 64),
        ("record_design_epoch", "2027"),
    ),
)
def test_motive_capability_refuses_source_digest_and_epoch_inference(
    field: str, replacement: str, *, operation: PinnedAuthorityOperation
) -> None:
    evidence = _filing_evidence(operation=operation)
    record_design = evidence.m303.regimen_simplificado.regimen_snapshot.record_design
    mutated = record_design.model_copy(update={field: replacement})
    assert not m303_rectificativa_motive_is_applicable(
        registry_revision_id="2025",
        record_design=mutated,
        operation=operation,
    )


def test_a_revision_whose_design_carries_no_motive_is_not_applicable_rather_than_missing(
    *, operation: PinnedAuthorityOperation
) -> None:
    """The early-2024 design has no rectificativa motive field, so it admits none."""
    evidence = _filing_evidence(operation=operation)
    record_design = evidence.m303.regimen_simplificado.regimen_snapshot.record_design

    assert not m303_rectificativa_motive_is_applicable(
        registry_revision_id="2024-hasta-08-y-2t",
        record_design=record_design,
        operation=operation,
    )


@pytest.mark.parametrize(
    ("motive", "expected"),
    (
        (M303RectificativaMotive.RECTIFICACIONES, (True, False)),
        (M303RectificativaMotive.DISCREPANCIA_CRITERIO_ADMINISTRATIVO, (False, True)),
        (None, (None, None)),
    ),
)
def test_two_motive_producer_keys_have_the_complete_truth_table(
    motive: M303RectificativaMotive | None,
    expected: tuple[bool | None, bool | None],
) -> None:
    evidence = (
        AmendmentEvidence(
            kind=FilingDeclarationKind.RECTIFICATIVA,
            m303_rectificativa_motive=motive,
            original_aeat_receipt=_RECEIPT,
        )
        if motive is not None
        else None
    )
    values = m303_rectificativa_motive_producer_values(evidence)
    assert set(values) == {
        FilingProducerKey.AMENDMENT_M303_MOTIVE_RECTIFICACIONES,
        FilingProducerKey.AMENDMENT_M303_MOTIVE_DISCREPANCIA_CRITERIO_ADMINISTRATIVO,
    }
    assert tuple(values.values()) == expected


def test_export_refuses_command_substitution_and_derives_persisted_receipt(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    work_unit, _, target, receipt, _, revision = _authorities(operation=operation)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label="S92") as runtime:
        objects = runtime.repository
        work_repo = WorkUnitCatalogueRepository(objects=objects)
        filing_repo = ModeloRecordCatalogueRepository(objects=objects)
        work_repo.save(build_work_unit_catalogue((work_unit,)))
        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        JustificanteRepository(objects=objects).save(receipt)
        justificante_repo = JustificanteRepository(objects=objects)
        exact = AmendmentEvidence(
            kind=FilingDeclarationKind.RECTIFICATIVA,
            m303_rectificativa_motive=M303RectificativaMotive.RECTIFICACIONES,
            original_aeat_receipt=_RECEIPT,
        )
        command = ModeloExportCommand(
            calculation_revision_id=revision.calculation_revision_id,
            output_path=tmp_path / "s92.303",
            actor="operator",
            amendment_evidence=exact,
        )
        derived_command = command.model_copy(update={"amendment_evidence": None})
        assert (
            resolve_persisted_amendment_export_evidence(
                derived_command,
                revision,
                work_unit=work_unit,
                workflow_profile=_profile(),
                work_unit_repository=work_repo,
                filing_repository=filing_repo,
                justificante_repository=justificante_repo,
                operation=operation,
            )
            == exact
        )
        assert (
            resolve_persisted_amendment_export_evidence(
                command,
                revision,
                work_unit=work_unit,
                workflow_profile=_profile(),
                work_unit_repository=work_repo,
                filing_repository=filing_repo,
                justificante_repository=justificante_repo,
                operation=operation,
            )
            == exact
        )

        substitutions = (
            exact.model_copy(
                update={
                    "m303_rectificativa_motive": M303RectificativaMotive.DISCREPANCIA_CRITERIO_ADMINISTRATIVO,
                }
            ),
            exact.model_copy(update={"original_aeat_receipt": "9999999999999"}),
            exact.model_copy(update={"kind": FilingDeclarationKind.SUSTITUTIVA}),
        )
        for replacement in substitutions:
            substituted = command.model_copy(update={"amendment_evidence": replacement})
            with pytest.raises(ModeloExportError):
                resolve_persisted_amendment_export_evidence(
                    substituted,
                    revision,
                    work_unit=work_unit,
                    workflow_profile=_profile(),
                    work_unit_repository=work_repo,
                    filing_repository=filing_repo,
                    justificante_repository=justificante_repo,
                    operation=operation,
                )


def test_export_amendment_gate_refuses_missing_injected_justificante_authority(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """Export amendment authority cannot infer a receipt repository at the application boundary."""
    work_unit, _, target, _, _, revision = _authorities(operation=operation)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label="S92 export gate") as runtime:
        objects = runtime.repository
        work_repo = WorkUnitCatalogueRepository(objects=objects)
        filing_repo = ModeloRecordCatalogueRepository(objects=objects)
        work_repo.save(build_work_unit_catalogue((work_unit,)))
        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        command = ModeloExportCommand(
            calculation_revision_id=revision.calculation_revision_id,
            output_path=tmp_path / "s92.303",
            actor="operator",
        )

        with pytest.raises(ModeloExportError) as raised:
            resolve_persisted_amendment_export_evidence(
                command,
                revision,
                work_unit=work_unit,
                workflow_profile=_profile(),
                work_unit_repository=work_repo,
                filing_repository=filing_repo,
                justificante_repository=None,
                operation=operation,
            )

        assert raised.value.context is not None
        assert raised.value.context["cause"] == "amendment export requires injected justificante repository authority"


def test_public_export_requires_injected_persisted_justificante_authority(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """Persisted receipt state does not bypass the application port boundary."""
    work_unit, baseline_revision, target, receipt, context, revision = _authorities(operation=operation)
    # A calculation makes its revision the work unit's current one; export refuses a work unit without one.
    work_unit = work_unit.model_copy(update={"current_calculation_revision_id": revision.calculation_revision_id})
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID, label="S92 public export") as runtime:
        objects = runtime.repository
        work_repo = WorkUnitCatalogueRepository(objects=objects)
        filing_repo = ModeloRecordCatalogueRepository(objects=objects)
        calculation_repo = CalculationRevisionCatalogueRepository(
            objects=objects,
            m303_rectificativa_taxpayer_tax_id=_TAX_ID,
        )
        work_repo.save(build_work_unit_catalogue((work_unit,)))
        filing_repo.save(ModeloRecordCatalogue(records={target.filing_record_id: target}), operation=operation)
        JustificanteRepository(objects=objects).save(receipt)
        calculation_repo.save(
            CalculationRevisionCatalogue.model_validate(
                {
                    "revisions": {
                        baseline_revision.calculation_revision_id: baseline_revision,
                        revision.calculation_revision_id: revision,
                    }
                },
                context=authority_context(operation, extra={CALCULATION_REVISION_AGGREGATE_CONTEXT_KEY: context}),
            ),
            operation=operation,
        )

        with pytest.raises(ModeloExportError) as raised, bundled_indexed_authority().operation() as operation:
            export_modelo_revision(
                ModeloExportCommand(
                    calculation_revision_id=revision.calculation_revision_id,
                    output_path=tmp_path / "public-default.303",
                    actor="operator",
                ),
                workflow_profile=_profile(),
                export_ports=replace(
                    build_modelo_export_ports(
                        bucket_id=_BUCKET_ID,
                        m303_rectificativa_taxpayer_tax_id=_TAX_ID,
                        operation=operation,
                    ),
                    justificante=None,
                ),
                operation=operation,
            )

        assert raised.value.context is not None
        assert raised.value.context["cause"] == "amendment export requires injected justificante repository authority"


def test_m303_motive_is_refused_for_another_modelo_snapshot(operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(FilingProducerSnapshotError, match="valid only for modelo 303"):
        build_filing_producer_snapshot(
            authority=operation,
            modelo=Modelo("111"),
            taxpayer_tax_id="12345678Z",
            taxpayer_identity=TaxpayerIdentityFacts(
                legal_name=None,
                given_name="Ana",
                surnames="Prueba",
                full_name="Ana Prueba",
            ),
            presenter=PresenterIdentity(tax_id="00000000T", full_name="Gestoría Prueba"),
            model_profile=Modelo111ProfileFacts(
                colegio_concertado=False, colegio_concertado_origin=FieldOrigin.OPERATOR
            ),
            elections=FilingElectionFacts(
                result_disposition=ResultDisposition.NEGATIVA,
                payment=PaymentElection.INGRESO,
                refund=RefundElection.COMPENSAR,
                prior_domiciliation=PriorDomiciliationElection.KEEP,
            ),
            amendment_evidence=AmendmentEvidence(
                kind=FilingDeclarationKind.RECTIFICATIVA,
                m303_rectificativa_motive=M303RectificativaMotive.RECTIFICACIONES,
                original_aeat_receipt=_RECEIPT,
            ),
            refund_account=None,
            charge_account=None,
            m303_filing_facts=None,
        )


def test_non_rectificativa_motive_state_refuses() -> None:
    with pytest.raises(ModeloValidationError, match="valid only for amendment kind rectificativa"):
        CalculationRevisionAmendmentIdentity(
            kind=FilingDeclarationKind.COMPLEMENTARIA,
            amends_filing_record_id="f" * 64,
            m303_rectificativa_motive=M303RectificativaMotive.RECTIFICACIONES,
        )


def test_public_work_amend_parser_refuses_free_text_motive() -> None:
    result = invoke_cached_cli(
        [
            "app",
            "modelo",
            "work",
            "amend",
            "--from-filing-record",
            "f" * 64,
            "--kind",
            "rectificativa",
            "--m303-rectificativa-motive",
            "operator prose",
            "--reason",
            "operator prose",
            "--set",
            "07=1.00",
        ]
    )
    assert result.exit_code != 0
    assert "Traceback" not in result.output
