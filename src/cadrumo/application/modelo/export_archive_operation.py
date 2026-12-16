"""Registered profile-worker build of a Modelo export archive."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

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
from ...core.time.clock import now, today_madrid
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.modelos.filing_text import ModeloActorLabel
from ...domain.transactions.own_accounts import OwnAccountId
from ..filing.export_verification import FilingExportValidatedPayload
from ..ledger.commit_fence import LedgerCommitAttemptTracker, run_with_ledger_commit_fence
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
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.public_period import PublicPeriod
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
    OperationSchemaBindingV1,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .export import export_modelo_revision
from .export_archive import ExportArchiveBuildResult, ExportArchiveError, build_export_archive
from .export_archive_summary import ExportArchiveTaxpayer
from .export_archive_text import ExportArchiveNote
from .export_contracts import ModeloExportCommand, ModeloExportResult
from .export_ports import ModeloExportPortsFactory
from .lifecycle_view_refusal_doors import unit_status_verdict
from .operation_shared import ModeloWorkVerifyProfileResolver
from .profile_export_binding import resolve_export_identity
from .refusal_door_verdicts import caller_defect_verdict
from .verification_repository_ports import VerificationRepositoryBundleFactory
from .work_create_policy import work_profile_as_of

MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID = "modelo.export_archive.build"


class ModeloExportArchiveBuildRequest(BaseModel):
    """Exact revision and operator output, stored by secure reference.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    calculation_revision_id: CalculationRevisionId
    output_path: Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
    actor: ModeloActorLabel
    refund_election: RefundElection = RefundElection.COMPENSAR
    payment_election: PaymentElection = PaymentElection.INGRESO
    prior_domiciliation_election: PriorDomiciliationElection = PriorDomiciliationElection.KEEP
    charge_account_id: OwnAccountId | None = None
    refund_account_id: OwnAccountId | None = None
    notes: ExportArchiveNote = ""

    @model_validator(mode="after")
    def _absolute_output(self) -> Self:
        if not Path(self.output_path).is_absolute():
            raise ValueError("export archive output path must be absolute")
        return self


class ModeloExportArchiveBuildPublicResultV1(BaseModel):
    """Complete build receipt and export event, without archive bytes."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    output_path: str = Field(min_length=1)
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: PublicPeriod
    revision_state: str = Field(min_length=1)
    built_at: datetime
    built_by: ModeloActorLabel
    file_names: tuple[str, ...] = Field(min_length=1)
    export_bucket_event_id: str = Field(min_length=1, max_length=128)

    @classmethod
    def from_results(cls, build: ExportArchiveBuildResult, *, export_bucket_event_id: str) -> Self:
        """Carry the full archive receipt and export event without archive bytes."""
        return cls(
            output_path=str(build.output_path),
            work_unit_id=build.work_unit_id,
            calculation_revision_id=build.calculation_revision_id,
            modelo=build.modelo,
            filing_year=build.filing_year,
            period=PublicPeriod.from_period(build.period),
            revision_state=build.revision_state,
            built_at=build.built_at,
            built_by=build.built_by,
            file_names=build.file_names,
            export_bucket_event_id=export_bucket_event_id,
        )

    def to_result(self) -> ExportArchiveBuildResult:
        """Restore the canonical build receipt for CLI rendering."""
        return ExportArchiveBuildResult(
            output_path=Path(self.output_path),
            work_unit_id=self.work_unit_id,
            calculation_revision_id=self.calculation_revision_id,
            modelo=self.modelo,
            filing_year=self.filing_year,
            period=self.period.to_period(),
            revision_state=self.revision_state,
            built_at=self.built_at,
            built_by=self.built_by,
            file_names=self.file_names,
        )


def _require_export_archive_export_identity(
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


def _archive_taxpayer(profile_id: str, *, operation: PinnedAuthorityOperation) -> ExportArchiveTaxpayer | None:
    """The filer the fichero names, through the one export identity resolver; ``None`` without a name."""
    identity = resolve_export_identity(bucket_id=profile_id, operation=operation)
    if identity is None:
        return None
    presenter, taxpayer = identity
    if taxpayer.full_name is None:
        return None
    return ExportArchiveTaxpayer(tax_id=presenter.tax_id, name=taxpayer.full_name)


class _DraftPayloadCollector:
    """Hold the validated filing file bytes in memory for the archive being built."""

    def __init__(self) -> None:
        self._payload: bytes | None = None

    def consume_validated_payload(self, payload: FilingExportValidatedPayload) -> None:
        self._payload = payload.payload

    def collected(self, exported: ModeloExportResult) -> bytes:
        """Return the bytes the export receipt describes, refusing any other."""
        if self._payload is None or sha256_hex(self._payload) != exported.file_sha256:
            raise ExportArchiveError(
                translated_message="application.modelo.errors.export_archive_generic",
                context={
                    "calculation_revision_id": exported.calculation_revision_id,
                    "detail": "exported draft bytes do not match the export receipt",
                },
                precondition_verdict=caller_defect_verdict("export_archive_export_receipt"),
            )
        return self._payload


class ModeloExportArchiveBuildExecutor:
    """Keep export, revision capture, in-memory filing file, and archive write in one worker."""

    def __init__(
        self,
        *,
        profile_resolver: ModeloWorkVerifyProfileResolver,
        export_ports_factory: ModeloExportPortsFactory,
        repositories: VerificationRepositoryBundleFactory,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        self._profile_resolver = profile_resolver
        self._export_ports_factory = export_ports_factory
        self._repositories = repositories
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self, request: OperationRequest[ModeloExportArchiveBuildRequest], context: OperationExecutorContext
    ) -> str:
        """Publish the archive within the worker's irreversible authority guard."""
        payload = request.payload
        if (
            request.definition_id != MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID
            or context.identity.subject_ref != request.subject_ref
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        await context.events.phase("modelo.export_archive.build.preconditions")
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=payload.actor)
        # Every write the build can make -- the export event and the archive
        # file -- passes this tracker, which journals a possible effect only
        # when one actually begins. A refusal of the export's preconditions
        # therefore settles refused with no effect, not as an unknown failure.
        writes = LedgerCommitAttemptTracker()

        def publish() -> ModeloExportArchiveBuildPublicResultV1:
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
                workflow_profile = self._profile_resolver(
                    context.authority_operation, as_of=work_profile_as_of(unit.period, today=today_madrid())
                )
                # The filing file bytes stay in memory until they are archived:
                # the archive at ``output`` is the only artefact that carries them.
                draft = _DraftPayloadCollector()
                export_ports = self._export_ports_factory(
                    bucket_id=profile_id,
                    m303_rectificativa_taxpayer_tax_id=workflow_profile.tax_id,
                    operation=context.authority_operation,
                    mutation_writer=writes.call_writer,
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
                    mutation_writer=writes.call_writer,
                    payload_consumer=draft,
                )
                _require_export_archive_export_identity(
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
                    raise ExportArchiveError(
                        translated_message="application.modelo.errors.export_archive_generic",
                        context={
                            "calculation_revision_id": payload.calculation_revision_id,
                            "detail": "calculation or work unit changed during export",
                        },
                        precondition_verdict=unit_status_verdict("export_archive_export_view", unit.work_unit_id),
                    )
                filing_bytes = draft.collected(exported)
                invoices = export_ports.invoices.load(operation=context.authority_operation).invoices
                taxpayer = _archive_taxpayer(profile_id, operation=context.authority_operation)
                language = served_words_language()
                built: list[ExportArchiveBuildResult] = []

                def write_archive() -> None:
                    output.parent.mkdir(parents=True, exist_ok=True)
                    built.append(
                        build_export_archive(
                            revision=revision,
                            work_unit=unit,
                            filing_bytes=filing_bytes,
                            output_path=output,
                            built_by=actor,
                            operation=context.authority_operation,
                            invoices=invoices,
                            taxpayer=taxpayer,
                            language=language,
                            notes=payload.notes,
                        )
                    )

                writes.call_writer(write_archive)
            return ModeloExportArchiveBuildPublicResultV1.from_results(
                built[0], export_bucket_event_id=exported.bucket_event_id
            )

        try:
            result = await run_with_ledger_commit_fence(
                publish, tracker=writes, context=context, task_name="modelo-export-archive-build"
            )
        except BaseException:
            # A failure after a write began cannot prove what the earlier
            # writes left behind, whatever each of them reported.
            if writes.attempt_count:
                await context.events.effect(OperationEffect.UNKNOWN)
            raise
        return await context.operands.put(result, written_at=now())


def build_modelo_export_archive_build_definition(
    *,
    profile_resolver: ModeloWorkVerifyProfileResolver,
    export_ports_factory: ModeloExportPortsFactory,
    repositories: VerificationRepositoryBundleFactory,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Register one irreversible, secure-reference archive publication.

    Parameter types: ``profile_resolver`` (:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`).
    """

    def build() -> ModeloExportArchiveBuildExecutor:
        return ModeloExportArchiveBuildExecutor(
            profile_resolver=profile_resolver,
            export_ports_factory=export_ports_factory,
            repositories=repositories,
            execution_caller_reader=execution_caller_reader,
        )

    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID,
        request_type=ModeloExportArchiveBuildRequest,
        subject_reference=OperationSubjectReferenceV1.stored_work_unit("calculation_revision_id"),
        result_type=ModeloExportArchiveBuildPublicResultV1,
        executor_factory=OperationExecutorFactory(
            request_type=ModeloExportArchiveBuildRequest,
            executor_type=ModeloExportArchiveBuildExecutor,
            build=build,
        ),
        phase_codes=("modelo.export_archive.build.preconditions",),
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
        public_error_detail=True,
    )


def build_modelo_export_archive_build_registration(
    definition: OperationDefinition, *, access_resolver: OperationAccessResolver | None = None
) -> OperationPublicDefinitionRegistrationV1:
    """Bind version-one public schemas and the composition-owned period gate."""
    return OperationPublicDefinitionRegistrationV1.compose(
        definition=definition,
        request_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".request",
            schema_version=1,
            model_type=ModeloExportArchiveBuildRequest,
        ),
        result_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".result",
            schema_version=1,
            model_type=ModeloExportArchiveBuildPublicResultV1,
        ),
        access_resolver=access_resolver,
    )


__all__ = [
    "MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID",
    "ModeloExportArchiveBuildPublicResultV1",
    "ModeloExportArchiveBuildRequest",
    "build_modelo_export_archive_build_definition",
    "build_modelo_export_archive_build_registration",
]
