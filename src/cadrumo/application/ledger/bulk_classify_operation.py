"""Registered exact-profile CSV classification through canonical batch custody."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.submission_payload import SUBMISSION_PAYLOAD_MAX_BYTES

from ...core.config import override_settings
from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.transactions.errors import TransactionValidationError
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.refusal_evidence import OperationRefusalEvidence
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPorts, LedgerActionPortsFactory, require_exact_ledger_action_ports
from .actions_classification import bulk_classify_from_csv
from .commit_fence import (
    LedgerCommitAttemptTracker,
    is_guaranteed_prewrite_failure,
    is_refused_before_any_write,
    run_with_ledger_commit_fence,
    tracked_revision_guarded_repository,
)
from .models import BulkClassifyResult
from .persistence_ports import LedgerWriteRefusedBeforeWriteError
from .protocols import RevisionGuardedTransactionCatalogueCoCommitWriterProtocol
from .read_access import resolve_ledger_request_commit_access
from .validation_messages import ledger_refusal_messages

LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID = "ledger.classify.bulk"
LEDGER_BULK_CLASSIFY_VALIDATION_REFUSAL_CODE = "REFUSED_CLI_VALIDATION_BOUNDARY"
_CLI_SOURCE_COMMAND = "aeat app ledger classify --file"
_MAX_VALIDATION_MESSAGES = 8
"""How many input refusals one rejected table reports."""
_VALIDATION_ERRORS = (
    TransactionValidationError,
    RegistryValidationError,
    ValidationError,
    ValueError,
    LedgerWriteRefusedBeforeWriteError,
)


def _require_complete_result(result: BulkClassifyResult) -> None:
    if result.total != result.applied + result.skipped + len(result.failures):
        raise ValueError("CSV classification result counts do not cover every row")
    if bool(result.applied) != bool(result.bucket_event_ids):
        raise ValueError("CSV classification applied rows and canonical events disagree")


def _require_validation_messages(messages: tuple[str, ...]) -> None:
    if not messages or any(not message for message in messages):
        raise ValueError("CSV classification validation refusal requires only its messages")


class LedgerBulkClassifyRequest(BaseModel):
    """Transient CSV operand retained only through encrypted request custody.

    The shared submission protocol bounds the complete encoded UTF-8 request.
    CSV rows remain governed by the canonical classification service. The
    operand is the classification table itself, never a path to one.
    Columns: transaction_id, classification (required); category_id, business_pct,
    usage_ratio_id, taxable_base, iva_rate, iva_amount, iva_category, irpf_category,
    arrendamiento_ref, inmueble_ref, gasto_capital_inmobiliario, posicion_ref,
    concepto_capital_mobiliario, notes (optional).
    Blank optional cells preserve existing values. Results report applied/skipped
    counts and each failed row; a batch is not atomic.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    csv_text: Annotated[str, Field(max_length=SUBMISSION_PAYLOAD_MAX_BYTES, repr=False)]
    actor: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE


class LedgerBulkClassifyProjection(BaseModel):
    """Complete private batch result or a guaranteed pre-write input refusal."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    outcome: Literal["classified", "validation_error"]
    result: BulkClassifyResult | None = None
    validation_messages: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _complete_outcome(self) -> LedgerBulkClassifyProjection:
        if self.outcome == "classified":
            if self.result is None or self.validation_messages:
                raise ValueError("CSV classification success requires its complete canonical result")
            _require_complete_result(self.result)
        elif self.result is not None:
            raise ValueError("CSV classification validation refusal requires only its messages")
        else:
            _require_validation_messages(self.validation_messages)
        return self


class LedgerBulkClassifyExecutionResult(BaseModel):
    """Encrypted worker result, including the exact-profile private projection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    projection: LedgerBulkClassifyProjection


def _require_revision_guarded_ports(
    ports: LedgerActionPorts,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> RevisionGuardedTransactionCatalogueCoCommitWriterProtocol:
    require_exact_ledger_action_ports(ports, bucket_id=bucket_id, operation=operation)
    if not isinstance(ports.transaction_repository, RevisionGuardedTransactionCatalogueCoCommitWriterProtocol):
        raise InternalInvariantError("CSV classification requires revision-guarded catalogue custody")
    return ports.transaction_repository


class LedgerBulkClassifyExecutor:
    """Run one canonical CSV batch with authority only at concrete writer entry."""

    def __init__(
        self,
        ports_factory: LedgerActionPortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain the trusted exact-profile ledger composition."""
        self._ports_factory = ports_factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self,
        request: OperationRequest[LedgerBulkClassifyRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Preserve batch row outcomes and classify effects from persistence receipts."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID)
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=payload.actor or bucket_id)
        operation = context.authority_operation
        ports = await asyncio.to_thread(self._ports_factory, bucket_id=bucket_id, operation=operation)
        repository = _require_revision_guarded_ports(ports, bucket_id=bucket_id, operation=operation)
        tracker = LedgerCommitAttemptTracker()
        # The fence keeps the store's id index and one-row writes: the batch resolves its
        # handles and writes its rows by key instead of reading the whole ledger.
        tracked_ports = replace(ports, transaction_repository=tracked_revision_guarded_repository(repository, tracker))

        def classify() -> BulkClassifyResult:
            # Row refusal reasons cross the worker boundary already rendered.
            # Use this invocation's locale rather than the worker's startup locale.
            with override_settings(cadrumo_output_language=payload.output_language.value):
                return bulk_classify_from_csv(
                    bucket_id=bucket_id,
                    csv_text=payload.csv_text,
                    actor=actor,
                    source_command=_CLI_SOURCE_COMMAND,
                    ports=tracked_ports,
                )

        try:
            result = await run_with_ledger_commit_fence(
                classify,
                tracker=tracker,
                context=context,
                task_name=LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID,
            )
        except _VALIDATION_ERRORS as error:
            if not (is_guaranteed_prewrite_failure(tracker) or is_refused_before_any_write(tracker)):
                raise
            await context.events.effect(OperationEffect.NONE)
            projection = LedgerBulkClassifyProjection(
                profile_id=payload.profile_id,
                outcome="validation_error",
                validation_messages=ledger_refusal_messages(
                    error, limit=_MAX_VALIDATION_MESSAGES, fallback="CSV classification input is invalid"
                ),
            )
            detail_ref = await context.operands.put(
                LedgerBulkClassifyExecutionResult(projection=projection), written_at=now()
            )
            return OperationRefusalEvidence(
                refusal_code=LEDGER_BULK_CLASSIFY_VALIDATION_REFUSAL_CODE, detail_ref=detail_ref
            )
        if tracker.has_uncertain_write or bool(result.bucket_event_ids) != tracker.confirmed_write:
            raise InternalInvariantError("CSV classification writer receipt disagrees with its canonical result")
        effect = OperationEffect.UPDATED if tracker.confirmed_write else OperationEffect.NONE
        await context.events.effect(effect)
        projection = LedgerBulkClassifyProjection(profile_id=payload.profile_id, outcome="classified", result=result)
        return await context.operands.put(LedgerBulkClassifyExecutionResult(projection=projection), written_at=now())


def _require_matching_result_identity(
    result: BaseModel, receipt: OperationTerminalReceipt
) -> LedgerBulkClassifyProjection:
    if (
        type(result) is not LedgerBulkClassifyExecutionResult
        or receipt.identity.definition_id != LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID
    ):
        raise ValueError("invalid CSV classification result or terminal definition")
    projection = result.projection
    if receipt.identity.subject_ref != profile_operation_subject(str(projection.profile_id)):
        raise ValueError("CSV classification result belongs to another profile")
    return projection


def _require_success_receipt(receipt: OperationTerminalReceipt, expected_effect: OperationEffect) -> None:
    if (
        receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.diagnostic_ref is not None
        or receipt.effect is not expected_effect
    ):
        raise ValueError("CSV classification success has an incompatible terminal receipt")


def _require_refusal_receipt(receipt: OperationTerminalReceipt) -> None:
    if (
        receipt.condition is not OperationTerminalCondition.REFUSED
        or receipt.refusal_ref != LEDGER_BULK_CLASSIFY_VALIDATION_REFUSAL_CODE
        or receipt.refusal_detail_ref is None
        or receipt.diagnostic_ref is not None
        or receipt.effect is not OperationEffect.NONE
    ):
        raise ValueError("CSV classification validation refusal has an incompatible terminal receipt")


def project_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Project a bulk classify result, checking its identity and receipt effect."""
    projection = _require_matching_result_identity(result, receipt)
    if projection.outcome == "classified":
        expected_effect = (
            OperationEffect.UPDATED
            if projection.result and projection.result.bucket_event_ids
            else OperationEffect.NONE
        )
        _require_success_receipt(receipt, expected_effect)
    else:
        _require_refusal_receipt(receipt)
    return projection


def build_ledger_bulk_classify_definition(
    ports_factory: LedgerActionPortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare exact-profile CSV classification with protected request and result."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID,
        request_type=LedgerBulkClassifyRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerBulkClassifyExecutionResult,
        executor_type=LedgerBulkClassifyExecutor,
        build=lambda: LedgerBulkClassifyExecutor(ports_factory, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        refusal_detail_codes=frozenset({LEDGER_BULK_CLASSIFY_VALIDATION_REFUSAL_CODE}),
    )


def resolve_ledger_bulk_classify_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require the exact profile, all-period disclosure and mutation authority."""
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=LEDGER_BULK_CLASSIFY_OPERATION_DEFINITION_ID,
        request_type=LedgerBulkClassifyRequest,
    )


def build_ledger_bulk_classify_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Enroll complete CSV row outcomes through the protected projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerBulkClassifyProjection,
        result_projector=project_result,
        access_resolver=resolve_ledger_bulk_classify_access,
    )
