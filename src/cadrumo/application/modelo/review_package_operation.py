"""Registered profile-worker build of a local Modelo review package."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.bucket_pointer import require_active_bucket_id
from ...core.filing_year import FilingYear
from ...core.hashing import sha256_hex
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    EFFECTS_WITHOUT_PARTIAL_COMMIT,
    OperationCancellation,
    OperationClosePolicy,
    OperationDeadline,
    OperationDurability,
    OperationEffect,
)
from ...core.payment_election import PaymentElection
from ...core.prior_domiciliation_election import PriorDomiciliationElection
from ...core.refund_election import RefundElection
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.transactions.own_accounts import OwnAccountId
from ..filing.export_verification import FilingExportValidatedPayload
from ..operations.access_port import OperationAccessResolver
from ..operations.capabilities import (
    OperationBaselinePolicy,
    OperationCapabilities,
    OperationConflictScope,
    OperationReplayPolicy,
    OperationRequestStoragePolicy,
    OperationSensitiveInputPolicy,
)
from ..operations.error_detail import served_words_language
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.public_period import PublicPeriod
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
    OperationSchemaBindingV1,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .export import export_modelo_revision
from .export_contracts import ModeloExportCommand, ModeloExportResult
from .export_ports import ModeloExportPortsFactory
from .lifecycle_view_refusal_doors import unit_status_verdict
from .profile_export_binding import resolve_export_identity
from .refusal_door_verdicts import caller_defect_verdict
from .review_package import (
    ReviewPackageActor,
    ReviewPackageBuildResult,
    ReviewPackageError,
    ReviewPackageManifest,
    build_review_package,
)
from .review_package_summary import ReviewPackageTaxpayer
from .review_package_text import ReviewPackageNote
from .verification_projection import ModeloRegistrySnapshotCoordinates
from .verification_repository_ports import VerificationRepositoryBundleFactory

MODELO_REVIEW_PACKAGE_BUILD_OPERATION_DEFINITION_ID = "modelo.review_package.build"


class ModeloReviewPackageBuildRequest(BaseModel):
    """Exact revision and operator output, stored by secure reference.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    calculation_revision_id: CalculationRevisionId
    output_path: Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
    actor: ReviewPackageActor
    refund_election: RefundElection = RefundElection.COMPENSAR
    payment_election: PaymentElection = PaymentElection.INGRESO
    prior_domiciliation_election: PriorDomiciliationElection = PriorDomiciliationElection.KEEP
    charge_account_id: OwnAccountId | None = None
    refund_account_id: OwnAccountId | None = None
    notes: ReviewPackageNote = ""

    @model_validator(mode="after")
    def _absolute_output(self) -> Self:
        if not Path(self.output_path).is_absolute():
            raise ValueError("review package output path must be absolute")
        return self


class ModeloReviewPackageManifestPublic(BaseModel):
    """Complete package-info descriptor with a public period coordinate."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    package_info_version: int = Field(ge=1)
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    registry_snapshot_ref: ModeloRegistrySnapshotCoordinates
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: PublicPeriod
    revision_state: str = Field(min_length=1)
    has_ledger_evidence: bool
    built_at: datetime
    built_by: ReviewPackageActor
    notes: ReviewPackageNote

    @model_validator(mode="after")
    def _canonical_manifest(self) -> Self:
        self.to_manifest()
        return self

    @classmethod
    def from_manifest(cls, manifest: ReviewPackageManifest) -> Self:
        """Project all canonical descriptor fields without coercive registry types."""
        return cls(
            package_info_version=manifest.package_info_version,
            work_unit_id=manifest.work_unit_id,
            calculation_revision_id=manifest.calculation_revision_id,
            registry_snapshot_ref=ModeloRegistrySnapshotCoordinates(
                modelo=manifest.registry_snapshot_ref.modelo,
                revision_id=manifest.registry_snapshot_ref.revision_id,
                modelo_year=manifest.registry_snapshot_ref.modelo_year,
                period=manifest.registry_snapshot_ref.period,
            ),
            modelo=manifest.modelo,
            filing_year=manifest.filing_year,
            period=PublicPeriod.from_period(manifest.period),
            revision_state=manifest.revision_state,
            has_ledger_evidence=manifest.has_ledger_evidence,
            built_at=manifest.built_at,
            built_by=manifest.built_by,
            notes=manifest.notes,
        )

    def to_manifest(self) -> ReviewPackageManifest:
        """Restore the exact registry reference through its canonical model."""
        return ReviewPackageManifest(
            package_info_version=self.package_info_version,
            work_unit_id=self.work_unit_id,
            calculation_revision_id=self.calculation_revision_id,
            registry_snapshot_ref=RegistrySnapshotRef(
                modelo=self.registry_snapshot_ref.modelo,
                revision_id=self.registry_snapshot_ref.revision_id,
                modelo_year=self.registry_snapshot_ref.modelo_year,
                period=self.registry_snapshot_ref.period,
            ),
            modelo=self.modelo,
            filing_year=self.filing_year,
            period=self.period.to_period(),
            revision_state=self.revision_state,
            has_ledger_evidence=self.has_ledger_evidence,
            built_at=self.built_at,
            built_by=self.built_by,
            notes=self.notes,
        )


class ModeloReviewPackageBuildPublicResultV1(BaseModel):
    """Complete build receipt and export event, without package bytes."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    output_path: str = Field(min_length=1)
    manifest: ModeloReviewPackageManifestPublic
    corpus_root_name: str = Field(min_length=1)
    member_count: int = Field(ge=1)
    export_bucket_event_id: str = Field(min_length=1, max_length=128)
    handoff_required: Literal[True] = True

    @classmethod
    def from_results(cls, build: ReviewPackageBuildResult, *, export_bucket_event_id: str) -> Self:
        """Carry the full package receipt and export event without draft bytes."""
        return cls(
            output_path=str(build.output_path),
            manifest=ModeloReviewPackageManifestPublic.from_manifest(build.manifest),
            corpus_root_name=build.corpus_root_name,
            member_count=build.member_count,
            export_bucket_event_id=export_bucket_event_id,
        )

    def to_result(self) -> ReviewPackageBuildResult:
        """Restore the canonical build receipt for existing CLI rendering."""
        return ReviewPackageBuildResult(
            output_path=Path(self.output_path),
            manifest=self.manifest.to_manifest(),
            corpus_root_name=self.corpus_root_name,
            member_count=self.member_count,
        )


def _require_review_package_export_identity(
    exported: ModeloExportResult,
    *,
    profile_id: str,
    work_unit_id: WorkUnitId,
    calculation_revision_id: CalculationRevisionId,
) -> None:
    """Admit the export receipt before rechecking the captured repository revisions."""
    if (
        exported.bucket_id != profile_id
        or exported.work_unit_id != work_unit_id
        or exported.calculation_revision_id != calculation_revision_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def _package_taxpayer(profile_id: str, *, operation: PinnedAuthorityOperation) -> ReviewPackageTaxpayer | None:
    """The filer the fichero names, through the one export identity resolver; ``None`` without a name."""
    identity = resolve_export_identity(bucket_id=profile_id, operation=operation)
    if identity is None:
        return None
    presenter, taxpayer = identity
    if taxpayer.full_name is None:
        return None
    return ReviewPackageTaxpayer(tax_id=presenter.tax_id, name=taxpayer.full_name)


class _DraftPayloadCollector:
    """Hold the validated fichero bytes in memory for the package being built."""

    def __init__(self) -> None:
        self._payload: bytes | None = None

    def consume_validated_payload(self, payload: FilingExportValidatedPayload) -> None:
        self._payload = payload.payload

    def collected(self, exported: ModeloExportResult) -> bytes:
        """Return the bytes the export receipt describes, refusing any other."""
        if self._payload is None or sha256_hex(self._payload) != exported.file_sha256:
            raise ReviewPackageError(
                translated_message="application.modelo.errors.review_package_generic",
                context={
                    "calculation_revision_id": exported.calculation_revision_id,
                    "detail": "exported draft bytes do not match the export receipt",
                },
                precondition_verdict=caller_defect_verdict("review_package_export_receipt"),
            )
        return self._payload


class ModeloReviewPackageBuildExecutor:
    """Keep export, revision capture, in-memory draft, and package write in one worker."""

    def __init__(
        self,
        *,
        profile_resolver: Callable[[PinnedAuthorityOperation], TaxpayerProfile],
        export_ports_factory: ModeloExportPortsFactory,
        repositories: VerificationRepositoryBundleFactory,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        self._profile_resolver = profile_resolver
        self._export_ports_factory = export_ports_factory
        self._repositories = repositories
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self, request: OperationRequest[ModeloReviewPackageBuildRequest], context: OperationExecutorContext
    ) -> str:
        """Publish the package within the worker's irreversible authority guard."""
        payload = request.payload
        if (
            request.definition_id != MODELO_REVIEW_PACKAGE_BUILD_OPERATION_DEFINITION_ID
            or context.identity.subject_ref != request.subject_ref
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        await context.events.phase("modelo.review_package.build.preconditions")
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=payload.actor)

        def publish() -> ModeloReviewPackageBuildPublicResultV1:
            profile_id = str(payload.profile_id)
            if require_active_bucket_id() != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            bundle = self._repositories(profile_id, operation=context.authority_operation)
            if bundle.calculation.bucket_id != profile_id or bundle.work_unit.bucket_id != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            revisions, revision_token = bundle.calculation.load_revisioned(operation=context.authority_operation)
            revision = revisions.get(payload.calculation_revision_id)
            if revision is None or revision.work_unit_id != request.subject_ref:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            units, unit_token = bundle.work_unit.load_revisioned()
            unit = units.get(revision.work_unit_id)
            if unit is None or unit.bucket_id != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            output = Path(payload.output_path)
            with validating_governed_facts(context.authority_operation):
                workflow_profile = self._profile_resolver(context.authority_operation)
                output.parent.mkdir(parents=True, exist_ok=True)
                # The fichero bytes stay in memory until they are archived: the
                # package at ``output`` is the only artefact that carries them.
                draft = _DraftPayloadCollector()
                export_ports = self._export_ports_factory(
                    bucket_id=profile_id,
                    m303_rectificativa_taxpayer_tax_id=workflow_profile.tax_id,
                    operation=context.authority_operation,
                )
                exported = export_modelo_revision(
                    ModeloExportCommand(
                        calculation_revision_id=payload.calculation_revision_id,
                        output_path=output,
                        actor=actor,
                        refund_election=payload.refund_election,
                        payment_election=payload.payment_election,
                        prior_domiciliation_election=payload.prior_domiciliation_election,
                        charge_account_id=payload.charge_account_id,
                        refund_account_id=payload.refund_account_id,
                    ),
                    workflow_profile=workflow_profile,
                    operation=context.authority_operation,
                    export_ports=export_ports,
                    payload_consumer=draft,
                )
                _require_review_package_export_identity(
                    exported,
                    profile_id=profile_id,
                    work_unit_id=unit.work_unit_id,
                    calculation_revision_id=revision.calculation_revision_id,
                )
                _fresh_revisions, fresh_revision_token = bundle.calculation.load_revisioned(
                    operation=context.authority_operation
                )
                _fresh_units, fresh_unit_token = bundle.work_unit.load_revisioned()
                if fresh_revision_token != revision_token or fresh_unit_token != unit_token:
                    raise ReviewPackageError(
                        translated_message="application.modelo.errors.review_package_generic",
                        context={
                            "calculation_revision_id": payload.calculation_revision_id,
                            "detail": "calculation or work unit changed during export",
                        },
                        precondition_verdict=unit_status_verdict("review_package_export_view", unit.work_unit_id),
                    )
                built = build_review_package(
                    revision=revision,
                    work_unit=unit,
                    draft_bytes=draft.collected(exported),
                    output_path=output,
                    built_by=actor,
                    operation=context.authority_operation,
                    invoices=export_ports.invoices.load().invoices,
                    taxpayer=_package_taxpayer(profile_id, operation=context.authority_operation),
                    language=served_words_language(),
                    notes=payload.notes,
                )
            return ModeloReviewPackageBuildPublicResultV1.from_results(
                built, export_bucket_event_id=exported.bucket_event_id
            )

        async def commit() -> str:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                result = await asyncio.to_thread(publish)
                await context.events.effect(OperationEffect.UPDATED)
                return await context.operands.put(result, written_at=now())

        return await await_cancellation_complete(commit(), task_name="modelo-review-package-build")


def build_modelo_review_package_build_definition(
    *,
    profile_resolver: Callable[[PinnedAuthorityOperation], TaxpayerProfile],
    export_ports_factory: ModeloExportPortsFactory,
    repositories: VerificationRepositoryBundleFactory,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Register one irreversible, secure-reference package publication.

    Parameter types: ``profile_resolver`` (:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`).
    """

    def build() -> ModeloReviewPackageBuildExecutor:
        return ModeloReviewPackageBuildExecutor(
            profile_resolver=profile_resolver,
            export_ports_factory=export_ports_factory,
            repositories=repositories,
            execution_caller_reader=execution_caller_reader,
        )

    return OperationDefinition(
        definition_id=MODELO_REVIEW_PACKAGE_BUILD_OPERATION_DEFINITION_ID,
        request_type=ModeloReviewPackageBuildRequest,
        subject_reference=OperationSubjectReferenceV1.stored_work_unit("calculation_revision_id"),
        result_type=ModeloReviewPackageBuildPublicResultV1,
        executor_factory=OperationExecutorFactory(
            request_type=ModeloReviewPackageBuildRequest,
            executor_type=ModeloReviewPackageBuildExecutor,
            build=build,
        ),
        phase_codes=("modelo.review_package.build.preconditions",),
        interaction_kinds=frozenset(),
        capabilities=OperationCapabilities(
            durability=OperationDurability.RECORDED,
            cancellation=OperationCancellation.UNSUPPORTED,
            deadline=OperationDeadline.ABSENT,
            replay=OperationReplayPolicy.IDEMPOTENT_SUBMIT,
            baseline=OperationBaselinePolicy.REQUEST_BOUND,
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
            sensitive_input=OperationSensitiveInputPolicy.SECURE_REFERENCE,
            conflict_scope=OperationConflictScope.DEFINITION_SUBJECT,
            owned_resources=frozenset(),
            permitted_effects=EFFECTS_WITHOUT_PARTIAL_COMMIT,
            close_policy=OperationClosePolicy.DETACH_ALLOWED,
        ),
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
    )


def build_modelo_review_package_build_registration(
    definition: OperationDefinition, *, access_resolver: OperationAccessResolver | None = None
) -> OperationPublicDefinitionRegistrationV1:
    """Bind version-one public schemas and the composition-owned period gate."""
    return OperationPublicDefinitionRegistrationV1.compose(
        definition=definition,
        request_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".request",
            schema_version=1,
            model_type=ModeloReviewPackageBuildRequest,
        ),
        result_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".result",
            schema_version=1,
            model_type=ModeloReviewPackageBuildPublicResultV1,
        ),
        access_resolver=access_resolver,
    )


__all__ = [
    "MODELO_REVIEW_PACKAGE_BUILD_OPERATION_DEFINITION_ID",
    "ModeloReviewPackageBuildPublicResultV1",
    "ModeloReviewPackageBuildRequest",
    "build_modelo_review_package_build_definition",
    "build_modelo_review_package_build_registration",
]
