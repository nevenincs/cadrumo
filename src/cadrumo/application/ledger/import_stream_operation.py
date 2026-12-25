"""Registered operation and safe result for protected statement intake."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt

from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES, OperationReplayPolicy
from ..operations.execution_actor import OperationExecutionCallerReader
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.secret_submission import (
    LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,
    LEDGER_STATEMENT_INPUT_KIND,
    OperationEphemeralSecretDeclaration,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from .import_operation import (
    MAX_LEDGER_IMPORT_RATE_WORDS,
    LedgerImportExecutionResult,
    LedgerImportExecutor,
    LedgerImportFileRefusal,
    LedgerImportMixedNumberFormat,
    LedgerImportOperationPortsFactory,
    LedgerImportStreamRequest,
)
from .read_access import resolve_ledger_request_access


class LedgerImportStreamProjection(BaseModel):
    """Counts, digest and safe findings for one protected statement settlement."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    rows: NonNegativeInt
    imported: NonNegativeInt
    skipped: NonNegativeInt
    likely_duplicates: NonNegativeInt
    dry_run: bool
    source_sha256: ContentDigest | None = None
    rows_without_rate_count: NonNegativeInt = 0
    rows_without_rate_words: tuple[str, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_RATE_WORDS)
    """What leaves those rows without a euro value: one sentence per currency and cause, with its row count."""
    mixed_number_format: LedgerImportMixedNumberFormat | None = None
    """Only when the statement writes its amounts in both number formats: the one they were read in."""
    refusal: LedgerImportFileRefusal | None = None

    @property
    def settled_effect(self) -> OperationEffect:
        """Return the effect implied by the settled import counts."""
        return OperationEffect.UPDATED if not self.dry_run and self.imported else OperationEffect.NONE


def project_ledger_import_stream_result(
    result: BaseModel, terminal_receipt: OperationTerminalReceipt, /
) -> LedgerImportStreamProjection:
    """Project a protected statement with no transaction, account or source values."""
    if not isinstance(result, LedgerImportExecutionResult) or (
        terminal_receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or terminal_receipt.identity.definition_id != LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID
        or terminal_receipt.identity.subject_ref != profile_operation_subject(str(result.profile_id))
        or len(result.files) + len(result.refused_files) != 1
    ):
        raise ValueError("protected statement receipt does not match its exact operation")
    file = result.files[0] if result.files else None
    counts = file.result if file is not None else None
    projection = LedgerImportStreamProjection(
        profile_id=result.profile_id,
        rows=counts.rows if counts is not None else 0,
        imported=counts.imported if counts is not None else 0,
        skipped=counts.skipped if counts is not None else 0,
        likely_duplicates=counts.likely_duplicates if counts is not None else 0,
        dry_run=result.dry_run,
        source_sha256=file.source_sha256 if file is not None else None,
        rows_without_rate_count=len(counts.rows_without_rate) if counts is not None else 0,
        rows_without_rate_words=result.rows_without_rate_words,
        mixed_number_format=file.mixed_number_format if file is not None else None,
        refusal=result.refused_files[0] if result.refused_files else None,
    )
    if terminal_receipt.effect is not projection.settled_effect:
        raise ValueError("protected statement effect does not match its settled import result")
    return projection


def build_ledger_import_stream_definition(
    ports: LedgerImportOperationPortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare one-shot protected statement input and replay-safe canonical writes."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.PERSONS,
        definition_id=LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,
        request_type=LedgerImportStreamRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerImportExecutionResult,
        executor_type=LedgerImportExecutor,
        build=lambda: LedgerImportExecutor(ports, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES.model_copy(
            update={"replay": OperationReplayPolicy.NONE}
        ),
        ephemeral_secret=OperationEphemeralSecretDeclaration(
            secret_kind=LEDGER_STATEMENT_INPUT_KIND, lifetime=timedelta(minutes=1)
        ),
    )


def resolve_ledger_import_stream_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require the exact profile, with COMMIT permission for a stream apply."""
    return resolve_ledger_request_access(
        request,
        context,
        definition_id=LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,
        request_type=LedgerImportStreamRequest,
        commits=lambda payload: not payload.dry_run,
    )


def build_ledger_import_stream_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the protected statement request and its counts-only projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerImportStreamProjection,
        result_projector=project_ledger_import_stream_result,
        access_resolver=resolve_ledger_import_stream_access,
    )
