"""Exact-profile registered invoice linkage through the canonical atomic writer."""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.projection_pages import PROJECTION_DOCUMENT_MAX_BYTES

from ...core.errors.hierarchy import CoreValidationError
from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.hashing import canonical_json_bytes
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    EFFECTS_WITHOUT_PARTIAL_COMMIT,
    OperationCancellation,
    OperationClosePolicy,
    OperationDeadline,
    OperationDurability,
    OperationEffect,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.period import Period
from ...core.time.clock import now
from ...domain.buckets.event import BucketActorLabel
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.invoices.errors import InvoiceLinkError
from ..invoices.catalogue_selection import (
    InvoiceLookupRefusalReason,
    InvoiceLookupRefusedError,
    select_stored_invoice_id,
)
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import (
    OperationBaselinePolicy,
    OperationCapabilities,
    OperationConflictScope,
    OperationReplayPolicy,
    OperationRequestStoragePolicy,
    OperationSensitiveInputPolicy,
)
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_payload, require_operation_profile
from ..operations.refusal_evidence import OperationExecutorResult, OperationRefusalEvidence
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..review.filter import LedgerReviewStatus
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPorts, LedgerActionPortsFactory
from .actions_common import (
    build_manual_ledger_result,
    resolve_invoice_repository,
    resolve_row_writing_transaction_repository,
)
from .actions_manual import link_manual_transaction_invoice
from .commit_fence import (
    LedgerCommitAttemptTracker,
    RowTrackedLedgerTransactionRepository,
    run_with_ledger_commit_fence,
)
from .export_link_operation_ports import (
    resolve_export_link_access,
    settle_export_link_failure,
)
from .id_resolution import resolve_stored_transaction_id
from .manual_read import ledger_transaction_result_payload
from .transaction_projection import LedgerTransactionProjection

LEDGER_LINK_OPERATION_DEFINITION_ID = "ledger.link"
LEDGER_LINK_VALIDATION_REFUSAL_CODE = "REFUSED_LEDGER_LINK_VALIDATION"
_Identifier = Annotated[str, Field(min_length=1, max_length=64)]


class LedgerLinkValidationRefusedError(CoreValidationError):
    """Declared operator-correctable missing or cross-profile invoice refusal."""


class LedgerLinkRequest(BaseModel):
    """One transaction prefix and one existing invoice in the exact profile.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.

    ``output_language`` is the language the result's transaction link fields are named in.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    transaction_id: _Identifier
    invoice_id: _Identifier
    actor: Annotated[str, Field(max_length=64)] | None = None
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE


class LedgerLinkProjection(BaseModel):
    """The accepted mutation quintet and existing invoice-only link metadata.

    A movement may pay several invoices. ``transaction.invoice_id`` names the
    first invoice linked to it, which a later link to another invoice keeps;
    the later invoice records the movement on its own side.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    operation: Literal["link"] = "link"
    bucket_id: str
    transaction_id: _Identifier
    invoice_id: _Identifier
    actor: BucketActorLabel
    bucket_event_ids: Annotated[tuple[_Identifier, ...], Field(min_length=1, max_length=1)]
    review_status: LedgerReviewStatus
    transaction: LedgerTransactionProjection

    @model_validator(mode="after")
    def _exact_link(self) -> Self:
        if (
            self.bucket_id != str(self.profile_id)
            or self.transaction.transaction_id != self.transaction_id
            or self.transaction.invoice_id is None
        ):
            raise ValueError("ledger linkage result contradicts its profile or reciprocal link")
        return self


LedgerLinkRefusalReason = Literal[
    "missing_invoice", "ambiguous_invoice", "cross_bucket_invoice", "transaction_takes_no_invoice"
]
_MAX_AMBIGUOUS_INVOICE_CANDIDATES = 64


class LedgerLinkOperationResult(BaseModel):
    """Complete mutation result or closed canonical refusal without invoice values.

    ``invoice_id`` is the selector the operator supplied for a refusal and the one
    resolved invoice id for a completed link, so a prefix names its invoice in the
    result exactly as it does in the linked projection.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    transaction_id: _Identifier
    invoice_id: _Identifier
    outcome: Literal["linked", "refused"]
    projection: LedgerLinkProjection | None = None
    reason: LedgerLinkRefusalReason | None = None
    candidate_invoice_ids: Annotated[tuple[_Identifier, ...], Field(max_length=_MAX_AMBIGUOUS_INVOICE_CANDIDATES)] = ()

    @model_validator(mode="after")
    def _complete_outcome(self) -> Self:
        problem = _linked_result_problem(self) if self.outcome == "linked" else _refusal_result_problem(self)
        if problem is not None:
            raise ValueError(problem)
        return self


def _linked_result_problem(result: LedgerLinkOperationResult) -> str | None:
    """Why a linked result does not match its exact request, or ``None`` when it does."""
    projection = result.projection
    if (
        result.reason is not None
        or projection is None
        or projection.profile_id != result.profile_id
        or projection.invoice_id != result.invoice_id
        or result.candidate_invoice_ids
        or not projection.transaction_id.startswith(result.transaction_id.strip().lower())
    ):
        return "ledger linkage outcome differs from its exact request"
    return None


def _refusal_result_problem(result: LedgerLinkOperationResult) -> str | None:
    """Why a refusal is incomplete or carries candidates it may not, or ``None`` when it is closed."""
    if result.reason is None or result.projection is not None:
        return "ledger linkage refusal is incomplete"
    candidates = result.candidate_invoice_ids
    if result.reason == "ambiguous_invoice":
        if len(candidates) < 2 or len(set(candidates)) != len(candidates):
            return "ambiguous invoice linkage requires distinct candidates"
    elif candidates:
        return "only an ambiguous invoice selector carries candidates"
    return None


class LedgerLinkExecutionResult(BaseModel):
    """Encrypted result custody for the reviewed mutation receipt."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    result: LedgerLinkOperationResult


class LedgerLinkExecutor:
    """Delegate linkage and fence the single invoice/transaction/event co-commit."""

    def __init__(
        self,
        factory: LedgerActionPortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain the exact-profile canonical action-port factory."""
        self._factory = factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self, request: OperationRequest[BaseModel], context: OperationExecutorContext
    ) -> OperationExecutorResult:
        """Link the guarded records or return a closed prewrite refusal."""
        payload = require_access_request_payload(
            request,
            definition_id=LEDGER_LINK_OPERATION_DEFINITION_ID,
            payload_type=LedgerLinkRequest,
        )
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(request.definition_id)
        actor = execution_actor_label(
            self._execution_caller_reader, context, supplied=_supplied_link_actor(payload.actor)
        )
        tracker = LedgerCommitAttemptTracker()

        try:
            projection = await run_with_ledger_commit_fence(
                lambda: self._apply_link(payload, context, tracker, actor=actor),
                tracker=tracker,
                context=context,
                task_name=request.definition_id,
            )
        except InvoiceLookupRefusedError as error:
            if tracker.attempt_count or tracker.has_possible_write:
                await settle_export_link_failure(tracker, context, incomplete=False)
                raise
            return await _publish_link_refusal(
                request, payload, context, "ambiguous_invoice", candidate_invoice_ids=error.candidate_ids
            )
        except InvoiceLinkError as error:
            reason = _invoice_link_refusal_reason(error, payload)
            if tracker.attempt_count or tracker.has_possible_write or reason is None:
                await settle_export_link_failure(tracker, context, incomplete=False)
                raise
            return await _publish_link_refusal(request, payload, context, reason)
        except BaseException:
            await settle_export_link_failure(tracker, context, incomplete=False)
            raise
        if _link_result_requires_refusal(projection, tracker):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        result = LedgerLinkOperationResult(
            profile_id=payload.profile_id,
            transaction_id=payload.transaction_id,
            invoice_id=projection.invoice_id,
            outcome="linked",
            projection=projection,
        )
        return await context.operands.put(LedgerLinkExecutionResult(result=result), written_at=now())

    def _apply_link(
        self,
        payload: LedgerLinkRequest,
        context: OperationExecutorContext,
        tracker: LedgerCommitAttemptTracker,
        *,
        actor: str,
    ) -> LedgerLinkProjection:
        """Resolve and co-commit the canonical invoice link under registry authority."""
        profile_id = str(payload.profile_id)
        ports = self._factory(bucket_id=profile_id, operation=context.authority_operation)
        if ports.operation is not context.authority_operation:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        original = resolve_row_writing_transaction_repository(
            bucket_id=profile_id,
            repository=ports.transaction_repository,
        )
        repository = RowTrackedLedgerTransactionRepository(original, tracker)
        with validating_governed_facts(context.authority_operation):
            transaction_id = resolve_stored_transaction_id(
                payload.transaction_id, original, operation=context.authority_operation
            )
            result = link_manual_transaction_invoice(
                bucket_id=profile_id,
                transaction_id=transaction_id,
                invoice_id=_resolved_invoice_selector(payload.invoice_id, ports, profile_id),
                actor=actor,
                source_command="aeat app ledger link",
                ports=replace(ports, transaction_repository=repository),
                operation=context.authority_operation,
            )
            transaction = result.transactions.get(result.transaction_id)
            if transaction is None:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            canonical = ledger_transaction_result_payload(
                build_manual_ledger_result(profile_id, transaction, result.bucket_event_ids),
                authority=context.authority_operation,
            )
        return LedgerLinkProjection(
            profile_id=payload.profile_id,
            bucket_id=canonical.bucket_id,
            transaction_id=canonical.transaction_id,
            invoice_id=result.invoice_id,
            actor=actor,
            bucket_event_ids=result.bucket_event_ids,
            review_status=canonical.review_status,
            transaction=LedgerTransactionProjection.from_payload(
                canonical.transaction, language=payload.output_language
            ),
        )


def _resolved_invoice_selector(selector: str, ports: LedgerActionPorts, bucket_id: str) -> str:
    """Resolve an exact invoice id or unambiguous prefix through the catalogue selection rule.

    An unknown selector is returned unchanged so the linkage writer states the
    missing-invoice refusal against what the operator supplied; an ambiguous prefix
    raises the lookup refusal carrying its candidates.
    """
    invoices = resolve_invoice_repository(bucket_id=bucket_id, repository=ports.invoice_repository)
    try:
        return select_stored_invoice_id(invoices, selector)
    except InvoiceLookupRefusedError as refusal:
        if refusal.reason is InvoiceLookupRefusalReason.AMBIGUOUS:
            raise
        return selector


def _supplied_link_actor(actor: str | None) -> str:
    return (actor or "operator").strip() or "operator"


def _invoice_link_refusal_reason(
    error: InvoiceLinkError,
    payload: LedgerLinkRequest,
) -> LedgerLinkRefusalReason | None:
    facts = error.context
    selected = None if facts is None else facts.get("invoice_id")
    if facts is None or not isinstance(selected, str) or not selected.startswith(payload.invoice_id):
        return None
    if facts.get("transaction_bucket_id") == str(payload.profile_id):
        return "transaction_takes_no_invoice"
    if facts.get("command_bucket_id") == str(payload.profile_id) and "invoice_bucket_id" in facts:
        return "cross_bucket_invoice"
    if facts.get("bucket_id") == str(payload.profile_id):
        return "missing_invoice"
    return None


async def _publish_link_refusal(
    request: OperationRequest[BaseModel],
    payload: LedgerLinkRequest,
    context: OperationExecutorContext,
    reason: LedgerLinkRefusalReason,
    *,
    candidate_invoice_ids: tuple[str, ...] = (),
) -> OperationRefusalEvidence:
    result = LedgerLinkOperationResult(
        profile_id=payload.profile_id,
        transaction_id=payload.transaction_id,
        invoice_id=payload.invoice_id,
        outcome="refused",
        reason=reason,
        candidate_invoice_ids=candidate_invoice_ids,
    )
    async with context.cancellation.irreversible_section():
        require_operation_profile(request, context, payload.profile_id)
        await context.events.effect(OperationEffect.NONE)
        detail_ref = await context.operands.put(LedgerLinkExecutionResult(result=result), written_at=now())
    return OperationRefusalEvidence(refusal_code=LEDGER_LINK_VALIDATION_REFUSAL_CODE, detail_ref=detail_ref)


def _link_result_requires_refusal(projection: LedgerLinkProjection, tracker: LedgerCommitAttemptTracker) -> bool:
    return (
        not tracker.confirmed_write
        or tracker.has_uncertain_write
        or len(canonical_json_bytes(projection.model_dump(mode="json"))) > PROJECTION_DOCUMENT_MAX_BYTES
    )


def _link_receipt_identity_and_size_match(
    projection: LedgerLinkOperationResult,
    receipt: OperationTerminalReceipt,
) -> bool:
    return (
        receipt.identity.definition_id == LEDGER_LINK_OPERATION_DEFINITION_ID
        and receipt.identity.subject_ref == profile_operation_subject(str(projection.profile_id))
        and receipt.failure_error_code is None
        and receipt.diagnostic_ref is None
        and len(canonical_json_bytes(projection.model_dump(mode="json"))) <= PROJECTION_DOCUMENT_MAX_BYTES
    )


def _link_success_receipt_matches(receipt: OperationTerminalReceipt) -> bool:
    return receipt.condition is OperationTerminalCondition.SUCCEEDED and receipt.effect is OperationEffect.UPDATED


def _link_refusal_receipt_matches(receipt: OperationTerminalReceipt) -> bool:
    return (
        receipt.condition is OperationTerminalCondition.REFUSED
        and receipt.effect is OperationEffect.NONE
        and receipt.refusal_ref == LEDGER_LINK_VALIDATION_REFUSAL_CODE
        and receipt.refusal_detail_ref is not None
    )


def project_ledger_link_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> LedgerLinkOperationResult:
    """Require a successful atomic co-commit for the exact profile and purpose."""
    if type(result) is not LedgerLinkExecutionResult or not isinstance(result, LedgerLinkExecutionResult):
        raise ValueError("invalid ledger linkage result")
    projection = result.result
    if not _link_receipt_identity_and_size_match(projection, receipt):
        raise ValueError("ledger linkage result contradicts its terminal receipt")
    if projection.outcome == "linked":
        if not _link_success_receipt_matches(receipt):
            raise ValueError("ledger linkage success contradicts its terminal receipt")
    elif not _link_refusal_receipt_matches(receipt):
        raise ValueError("ledger linkage refusal contradicts its terminal receipt")
    return LedgerLinkOperationResult.model_validate(projection.model_dump(mode="python"), strict=True)


def resolve_ledger_link_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require exact whole-profile linkage and reviewed result destination consent."""
    payload = request.payload
    if (
        request.definition_id != LEDGER_LINK_OPERATION_DEFINITION_ID
        or type(payload) is not LedgerLinkRequest
        or not isinstance(payload, LedgerLinkRequest)
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    return resolve_export_link_access(request, context, profile_id=payload.profile_id, periods=frozenset[Period]())


def build_ledger_link_definition(
    factory: LedgerActionPortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Expose the existing value-safe link through the shared worker on all fronts."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_LINK_OPERATION_DEFINITION_ID,
        request_type=LedgerLinkRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerLinkExecutionResult,
        executor_type=LedgerLinkExecutor,
        build=lambda: LedgerLinkExecutor(factory, execution_caller_reader=execution_caller_reader),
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
        refusal_detail_codes=frozenset({LEDGER_LINK_VALIDATION_REFUSAL_CODE}),
        public_error_detail=True,
    )


def build_ledger_link_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the canonical strict mutation projection to exact purpose and consent."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerLinkOperationResult,
        result_projector=project_ledger_link_result,
        access_resolver=resolve_ledger_link_access,
    )
