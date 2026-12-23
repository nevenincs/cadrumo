"""Canonical public projection of one atomically read operation observation."""

from __future__ import annotations

from dataclasses import dataclass

from ...core.errors.hierarchy import CadrumoError
from ...core.operations import (
    LIFECYCLES_BEFORE_ANY_CANCELLATION_REQUEST,
    OperationCancellation,
    OperationInteractionKind,
    OperationLifecycle,
    OperationTerminalCondition,
)
from .frontend_projection import (
    OperationNoPendingInteractionV1,
    OperationOutsideApprovalV1,
    OperationPublicPendingInteractionV1,
    OperationPublicProgressV1,
    OperationPublicProjectionV1,
    OperationReviewAvailableInteractionV1,
    OperationReviewProjectionReferenceV1,
    OperationUnsupportedInteractionV1,
)
from .frontend_requests import (
    OperationObservationRefusalCode,
    OperationObservationRefusalV1,
    OperationObservationRequestV1,
    OperationObservationResultV1,
    OperationObservationSuccessV1,
    OperationObservationVersionHeader,
    OperationPublicDiagnosticEventV1,
    OperationPublicEffectEventV1,
    OperationPublicEventPageV1,
    OperationPublicEventV1,
    OperationPublicInteractionEventV1,
    OperationPublicLogEventV1,
    OperationPublicNoticeEventV1,
    OperationPublicPhaseEventV1,
    OperationPublicProgressEventV1,
    OperationPublicReconciliationEventV1,
    OperationPublicTerminalEventV1,
)
from .interactions import OperationPendingInteraction
from .persistence.events import (
    OperationDiagnosticEvent,
    OperationEffectEvent,
    OperationEvent,
    OperationInteractionEvent,
    OperationLogRecord,
    OperationNoticeEvent,
    OperationPhaseEvent,
    OperationProgressEvent,
    OperationReconciliationEvent,
)
from .persistence.journal import (
    OperationObservationCursorAheadError,
    OperationObservationMaterialization,
    OperationObservationReader,
    OperationObservationUnknownOperationError,
    OperationPersistedSnapshot,
    OperationProgressFoldInput,
)
from .persistence.replay import OperationReplayStatus
from .registry import (
    OperationPublicContractSetV1,
    OperationPublicDefinitionContractV1,
    OperationRegistry,
    operation_public_schema_reference,
)

_SUPPORTED_OBSERVATION_VERSION = 1
_UNSUPPORTED_INTERACTION_CODE = "operation.interaction.unsupported"


@dataclass(frozen=True, slots=True)
class OperationObservationService:
    """Return one renderer-neutral projection without mutating operation state."""

    reader: OperationObservationReader
    registry: OperationRegistry

    async def observe(
        self,
        request: OperationObservationVersionHeader | OperationObservationRequestV1,
    ) -> OperationObservationResultV1:
        """Dispatch the current request version and collapse internal failures safely."""
        if request.observation_version != _SUPPORTED_OBSERVATION_VERSION:
            return _refusal(
                OperationObservationRefusalCode.UNSUPPORTED_VERSION,
                requested_version=request.observation_version,
            )
        if not isinstance(request, OperationObservationRequestV1):
            return _refusal(OperationObservationRefusalCode.INVALID_CURSOR, requested_version=1)
        try:
            materialization = await self.reader.read_observation(
                request.operation_id,
                request.after_cursor,
                limit=request.page_limit,
            )
        except OperationObservationUnknownOperationError:
            return _refusal(OperationObservationRefusalCode.UNKNOWN_OPERATION, requested_version=1)
        except OperationObservationCursorAheadError:
            return _refusal(OperationObservationRefusalCode.CURSOR_AHEAD, requested_version=1)
        except Exception:
            return _refusal(OperationObservationRefusalCode.OBSERVATION_UNAVAILABLE, requested_version=1)

        try:
            return self._project(materialization)
        except KeyError:
            return _refusal(
                OperationObservationRefusalCode.DEFINITION_CONTRACT_MISMATCH,
                requested_version=1,
            )
        except DefinitionContractMismatchError:
            return _refusal(
                OperationObservationRefusalCode.DEFINITION_CONTRACT_MISMATCH,
                requested_version=1,
            )
        except Exception:
            return _refusal(OperationObservationRefusalCode.OBSERVATION_UNAVAILABLE, requested_version=1)

    def _project(self, materialization: OperationObservationMaterialization) -> OperationObservationSuccessV1:
        snapshot = materialization.snapshot
        contract, contract_set = _validated_public_contract(self.registry, snapshot)
        progress, folded_phase = _fold_progress(materialization.progress_fold)
        if folded_phase != snapshot.phase_code:
            raise ValueError("progress fold phase disagrees with the anchored snapshot")
        projection = _project_operation_projection(
            snapshot,
            materialization=materialization,
            contract=contract,
            contract_set=contract_set,
            progress=progress,
            outside_approval=_fold_outside_approval(materialization),
        )
        return OperationObservationSuccessV1(
            projection=projection,
            event_page=_project_event_page(materialization),
        )


class DefinitionContractMismatchError(CadrumoError):
    """Internal signal converted to the typed definition-contract refusal."""


def _refusal(
    code: OperationObservationRefusalCode,
    *,
    requested_version: int | None,
) -> OperationObservationRefusalV1:
    return OperationObservationRefusalV1(
        code=code,
        requested_version=requested_version,
        diagnostic_ref=None,
    )


def _validated_public_contract(
    registry: OperationRegistry,
    snapshot: OperationPersistedSnapshot,
) -> tuple[OperationPublicDefinitionContractV1, OperationPublicContractSetV1]:
    """Return the registry contract anchored by ``snapshot`` or refuse its drift."""
    contract = registry.lookup_public_contract(snapshot.identity.definition_id)
    if snapshot.definition_contract_digest != contract.definition_contract_digest:
        raise DefinitionContractMismatchError
    contract_set = registry.public_contract_set
    if contract not in contract_set.definitions:
        raise DefinitionContractMismatchError
    return contract, contract_set


def _project_operation_projection(
    snapshot: OperationPersistedSnapshot,
    *,
    materialization: OperationObservationMaterialization,
    contract: OperationPublicDefinitionContractV1,
    contract_set: OperationPublicContractSetV1,
    progress: OperationPublicProgressV1 | None,
    outside_approval: OperationOutsideApprovalV1 | None,
) -> OperationPublicProjectionV1:
    """Project the anchored snapshot into its renderer-neutral public state."""
    receipt = snapshot.terminal_receipt
    financial_pending = (
        snapshot.financial_requirement is not None
        and snapshot.executor_entered_at is None
        and snapshot.lifecycle is OperationLifecycle.CREATED
    )
    return OperationPublicProjectionV1(
        operation_id=snapshot.operation_id,
        definition_id=snapshot.identity.definition_id,
        subject_ref=snapshot.identity.subject_ref,
        revision=snapshot.revision,
        anchor_cursor=materialization.anchor_cursor,
        definition_contract=contract,
        contract_set_digest=contract_set.contract_set_digest,
        lifecycle=snapshot.lifecycle,
        terminal_condition=snapshot.terminal_condition,
        effect=snapshot.effect,
        phase_code=snapshot.phase_code,
        started_at=snapshot.started_at,
        updated_at=snapshot.updated_at,
        progress=progress,
        close_policy=contract.close_policy,
        cancellation=contract.cancellation,
        cancellable_now=_cancellable_now(snapshot, contract, financial_pending),
        financial_operand_pending=financial_pending,
        financial_operand_cancelled_before_delivery=(
            snapshot.financial_requirement is not None
            and snapshot.executor_entered_at is None
            and snapshot.terminal_condition is OperationTerminalCondition.CANCELLED
        ),
        cancellation_requested=snapshot.cancellation_requested_at is not None,
        cancellation_acknowledged=snapshot.cancellation_acknowledged_at is not None,
        execution_deadline_at=snapshot.execution_deadline,
        cleanup_deadline_at=snapshot.cleanup_deadline,
        pending_interaction=_project_pending_interaction(snapshot.pending_interaction, contract),
        outside_approval=outside_approval,
        result_ref=None if receipt is None else receipt.result_ref,
        refusal_ref=None if receipt is None else receipt.refusal_ref,
        failure_error_code=None if receipt is None else receipt.failure_error_code,
        diagnostic_ref=None if receipt is None else receipt.diagnostic_ref,
    )


def _cancellable_now(
    snapshot: OperationPersistedSnapshot,
    contract: OperationPublicDefinitionContractV1,
    financial_pending: bool,
) -> bool:
    return (
        (
            financial_pending
            or (
                contract.cancellation is not OperationCancellation.UNSUPPORTED
                and snapshot.lifecycle in LIFECYCLES_BEFORE_ANY_CANCELLATION_REQUEST
            )
        )
        and snapshot.cancellation_requested_at is None
        and not snapshot.cancellation_deferred
    )


def _project_event_page(materialization: OperationObservationMaterialization) -> OperationPublicEventPageV1:
    """Project the replay page while retaining its anchored cursor semantics."""
    snapshot = materialization.snapshot
    replay = materialization.replay
    if replay.status is OperationReplayStatus.UNKNOWN_OPERATION:
        raise ValueError("an observation event page cannot project an unknown operation")
    replay_status = replay.status
    return OperationPublicEventPageV1(
        operation_id=snapshot.operation_id,
        anchor_cursor=materialization.anchor_cursor,
        requested_cursor=replay.requested_cursor,
        status=replay_status,
        events=tuple(_project_event(event) for event in replay.events),
        next_cursor=replay.next_cursor,
        restart_cursor=replay.restart_cursor,
    )


def _fold_progress(
    fold: OperationProgressFoldInput,
) -> tuple[OperationPublicProgressV1 | None, str | None]:
    checkpoint = fold.checkpoint
    phase_code = None if checkpoint is None else checkpoint.phase_code
    progress_event = None if checkpoint is None else checkpoint.progress_event
    for event in fold.events:
        if isinstance(event, OperationPhaseEvent):
            phase_code = event.phase_code
            progress_event = None
        elif isinstance(event, OperationProgressEvent):
            progress_event = event
    progress = (
        None
        if progress_event is None
        else OperationPublicProgressV1(
            completed=progress_event.completed,
            total=progress_event.total,
            unit_code=progress_event.unit_code,
            subject_code=progress_event.subject_code,
            phase_code=phase_code,
            event_sequence=progress_event.sequence,
            revision=progress_event.revision,
        )
    )
    return progress, phase_code


def _fold_outside_approval(materialization: OperationObservationMaterialization) -> OperationOutsideApprovalV1 | None:
    """Return the approval the person is being waited for; any later notice or phase change ends that wait."""
    if materialization.snapshot.lifecycle is OperationLifecycle.TERMINAL:
        return None
    fold = materialization.progress_fold
    notice = None if fold.checkpoint is None else fold.checkpoint.approval_notice
    for event in fold.events:
        if isinstance(event, OperationNoticeEvent):
            notice = event
        elif isinstance(event, OperationPhaseEvent):
            notice = None
    if notice is None or notice.expires_at is None:
        return None
    return OperationOutsideApprovalV1(
        notice_code=notice.notice_code,
        display_code=notice.display_code,
        expires_at=notice.expires_at,
    )


def _project_pending_interaction(
    pending: OperationPendingInteraction | None,
    contract: OperationPublicDefinitionContractV1,
) -> OperationPublicPendingInteractionV1:
    if pending is None:
        return OperationNoPendingInteractionV1()
    request = pending.request
    if request.kind not in contract.interaction_kinds:
        raise DefinitionContractMismatchError
    if request.kind is OperationInteractionKind.REVIEW:
        review_schema = contract.review_projection_schema
        response_schema = contract.interaction_response_schema
        if review_schema is None or response_schema is None:
            raise DefinitionContractMismatchError
        if request.response_schema_ref != operation_public_schema_reference(response_schema):
            raise DefinitionContractMismatchError
        reference = OperationReviewProjectionReferenceV1(
            operation_id=request.identity.operation_id,
            interaction_id=request.interaction_id,
            revision=request.revision,
            review_projection_schema=review_schema,
            definition_contract_digest=contract.definition_contract_digest,
            expires_at=request.expires_at,
        )
        return OperationReviewAvailableInteractionV1(
            operation_id=request.identity.operation_id,
            interaction_id=request.interaction_id,
            revision=request.revision,
            presentation_code=request.presentation_code,
            response_schema=response_schema,
            expires_at=request.expires_at,
            review_reference=reference,
        )
    kind = request.kind
    if kind is OperationInteractionKind.INPUT or kind is OperationInteractionKind.CHOICE:
        return OperationUnsupportedInteractionV1(
            interaction_kind=kind,
            interaction_id=request.interaction_id,
            revision=request.revision,
            presentation_code=request.presentation_code,
            unsupported_code=_UNSUPPORTED_INTERACTION_CODE,
            expires_at=request.expires_at,
        )
    raise ValueError("pending interaction kind has no public observation contract")


def _project_event(event: OperationEvent) -> OperationPublicEventV1:
    if isinstance(event, OperationPhaseEvent):
        return OperationPublicPhaseEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            phase_code=event.phase_code,
        )
    if isinstance(event, OperationProgressEvent):
        return OperationPublicProgressEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            completed=event.completed,
            total=event.total,
            unit_code=event.unit_code,
            subject_code=event.subject_code,
        )
    if isinstance(event, OperationLogRecord):
        return OperationPublicLogEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            severity=event.severity,
            diagnostic_ref=event.diagnostic_ref,
        )
    if isinstance(event, OperationEffectEvent):
        return OperationPublicEffectEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            effect=event.effect,
        )
    if isinstance(event, OperationNoticeEvent):
        return OperationPublicNoticeEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            notice_code=event.notice_code,
            display_code=event.display_code,
            expires_at=event.expires_at,
        )
    if isinstance(event, OperationReconciliationEvent):
        return OperationPublicReconciliationEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            outcome=event.outcome,
        )
    if isinstance(event, OperationDiagnosticEvent):
        return OperationPublicDiagnosticEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            diagnostic_ref=event.diagnostic_ref,
        )
    if isinstance(event, OperationInteractionEvent):
        return OperationPublicInteractionEventV1(
            revision=event.revision,
            sequence=event.sequence,
            timestamp=event.timestamp,
            code=event.code,
            interaction_id=event.interaction_id,
        )
    receipt = event.receipt
    return OperationPublicTerminalEventV1(
        revision=event.revision,
        sequence=event.sequence,
        timestamp=event.timestamp,
        code=event.code,
        condition=receipt.condition,
        effect=receipt.effect,
        result_ref=receipt.result_ref,
        refusal_ref=receipt.refusal_ref,
        failure_error_code=receipt.failure_error_code,
        diagnostic_ref=receipt.diagnostic_ref,
    )


__all__ = ["OperationObservationService"]
