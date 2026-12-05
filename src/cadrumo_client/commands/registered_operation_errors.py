"""Preserve registered CLI refusal detail, public failure facts and cleanup ownership."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel

from cadrumo.application.operations.definition_wording import served_operation_words
from cadrumo.application.operations.error_detail import (
    OperationErrorDetailKind,
    OperationErrorDetailV1,
    served_words_language,
)
from cadrumo.application.operations.models import OperationId
from cadrumo.core.async_cleanup import AsyncResourceCleanupError, merged_cleanup_owner
from cadrumo.core.errors.error_codes import get_registered_error_code, get_registered_error_code_by_code
from cadrumo.core.errors.hierarchy import CadrumoError, InternalInvariantError
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.core.request_faults import request_faults_text
from cadrumo.core.time.clock import now
from cadrumo_client.commands.errors import (
    CliOperationReplyUnreadableError,
    CliOperationStillRunningError,
    CliOutboundPayloadBoundaryError,
    CliRecordedOperationError,
    CliRefusedBoundaryError,
    CliUnexpectedBoundaryError,
)
from cadrumo_client.commands.registered_operation_contracts import (
    RegisteredOperationCompletion,
    RegisteredOperationProgress,
)
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError, frontend_failure_code
from cadrumo_client.transport.transport_cleanup import TransportCleanup


def redact_submission_refusal(error: FrontendRefusedError) -> FrontendRefusedError:
    """Project the typed refusal and retry owners across a protected request boundary."""
    redacted = FrontendRefusedError(
        error.reason,
        sign_in=error.sign_in,
        holder_operation_id=error.holder_operation_id,
        holder_started_at=error.holder_started_at,
        holder_releases_by=error.holder_releases_by,
    )
    owner = error.__dict__.get("_transport_cleanup")
    if isinstance(owner, TransportCleanup):
        redacted.__dict__["_transport_cleanup"] = owner
    cleanup = merged_cleanup_owner(error)
    if cleanup is not None:
        retained = cleanup.without_failure_details()
        redacted.__dict__["async_cleanup_error"] = retained
        if isinstance(error.__dict__.get("cleanup_error"), AsyncResourceCleanupError):
            redacted.__dict__["cleanup_error"] = retained
    return redacted


def map_registered_transport_failure(
    client: FrontendClient,
    operation_id: OperationId,
    error: Exception,
    progress: RegisteredOperationProgress,
    *,
    include_request_faults: bool = True,
) -> CliRefusedBoundaryError:
    """Map public failure facts while preserving the original transport cleanup owner."""
    mapped = submitted_operation_error(
        operation_id,
        frontend_failure_code(error),
        terminal_condition=progress.condition,
        effect=progress.effect,
        refusal_code=progress.refusal_code,
    )
    if (
        include_request_faults
        and isinstance(error, FrontendRefusedError)
        and error.request_faults
        and mapped.context is not None
    ):
        # The validators' own messages, as the runtime returned them for a request it refused as invalid.
        mapped.context["request_faults"] = request_faults_text(error.request_faults)
    for field in ("async_cleanup_error", "cleanup_error"):
        cleanup = error.__dict__.get(field)
        if isinstance(cleanup, AsyncResourceCleanupError):
            mapped.__dict__[field] = cleanup
    if isinstance(error.__dict__.get("_transport_cleanup"), TransportCleanup):
        mapped.__dict__["_transport_cleanup"] = client.cleanup_owner(primary_error=error)
    return mapped


def submitted_operation_error(
    operation_id: OperationId,
    code: str,
    *,
    terminal_condition: OperationTerminalCondition | None,
    effect: OperationEffect | None,
    refusal_code: str | None = None,
    detail: OperationErrorDetailV1 | None = None,
    diagnostic_ref: str | None = None,
) -> CliRefusedBoundaryError:
    """Retain an exact operation ID and its last observed effect on refusal.

    With the operation's recorded error detail, the error is the one the
    stopped executor raised: its code, message, context and verdict. Without
    it, a failure that recorded no registered code is an unexpected internal
    fault, never a refusal; anything else keeps its registered code.
    """
    facts = {
        "operation_id": str(operation_id),
        "effect": effect.value if effect is not None else "unknown",
    }
    if terminal_condition is not None:
        facts["terminal_condition"] = terminal_condition.value
    if detail is not None:
        return detailed_registered_operation_error(detail, facts)
    if (
        terminal_condition is OperationTerminalCondition.FAILED
        and refusal_code is None
        and code == OperationTerminalCondition.FAILED.value
    ):
        return _unexpected_operation_error(facts, diagnostic_ref)
    context = {**facts, "reason": code}
    if refusal_code is not None:
        context["refusal_code"] = refusal_code
    try:
        registered = get_registered_error_code_by_code(code)
    except InternalInvariantError:
        return CliRefusedBoundaryError(code, context=context)
    if registered.code == "REFUSED_REVIEW_UNKNOWN_KIND":
        # Reconstruct public vocabulary from its application owner. The runtime
        # records the refusal code without forwarding arbitrary exception
        # context, so the private submitted selector never crosses this seam.
        from cadrumo.application.review.operator import ACCEPTED_KINDS

        context["accepted_kinds"] = ", ".join(ACCEPTED_KINDS)
    return CliRecordedOperationError(registered.code, context=context)


def _unexpected_operation_error(facts: Mapping[str, str], diagnostic_ref: str | None) -> CliRefusedBoundaryError:
    """Keep observed effects and the optional diagnostic reference on an unregistered executor failure."""
    unexpected = get_registered_error_code(CliUnexpectedBoundaryError)
    fault: dict[str, object] = dict(facts)
    if diagnostic_ref is not None:
        fault["diagnostic_ref"] = diagnostic_ref
    return CliRecordedOperationError(unexpected.code, context=fault, translated_message=unexpected.message_key)


def invalid_completion_error[ResultT: BaseModel](
    completed: RegisteredOperationCompletion[ResultT],
    *,
    committed_effect: OperationEffect | None = None,
) -> CadrumoError:
    """Report a settled result its command cannot correlate with the request or receipt.

    ``committed_effect`` is the effect a mutating command's operation commits
    when it succeeds. An operation that settled with that effect, or one it
    could not know, keeps it: the reply is unreadable, the change is not
    refused, and a retry could repeat it. Any other reply, a read's included,
    is refused as an invalid frame, worded rather than shown as its code.
    """
    if committed_effect is not None and completed.effect in {committed_effect, OperationEffect.UNKNOWN}:
        return CliOperationReplyUnreadableError(
            operation_id=str(completed.operation_id),
            effect=completed.effect.value,
            terminal_condition=completed.terminal_condition.value,
        )
    context = {
        "operation_id": str(completed.operation_id),
        "effect": completed.effect.value,
        "reason": RefusalCode.INVALID_FRAME.value,
        "terminal_condition": completed.terminal_condition.value,
    }
    if completed.refusal_code is not None:
        context["refusal_code"] = completed.refusal_code
    return CliRefusedBoundaryError(
        translated_message="errors.refused.refused_cli_operation_reply_unreadable", context=context
    )


def detailed_registered_operation_error(
    detail: OperationErrorDetailV1, facts: Mapping[str, str]
) -> CliRecordedOperationError:
    """Rebuild the stopped executor's own error from its recorded public detail."""
    context: dict[str, object] = dict(detail.context_mapping())
    for key, value in facts.items():
        context.setdefault(key, value)
    if detail.context_entries_omitted:
        context.setdefault("context_entries_omitted", detail.context_entries_omitted)
    if detail.kind is OperationErrorDetailKind.RECORD_VALIDATION:
        # A record the application built failed its own contract: the
        # in-process boundary's classification, with the worker's projection.
        outbound = get_registered_error_code(CliOutboundPayloadBoundaryError)
        return CliRecordedOperationError(outbound.code, context=context, translated_message=outbound.message_key)
    if detail.error_code is None:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return CliRecordedOperationError(
        detail.error_code,
        context=context,
        translated_message=detail.message_key,
        precondition_verdict=detail.precondition_verdict(),
    )


def registered_operation_still_running(
    operation_id: OperationId,
    definition_id: str,
    progress: RegisteredOperationProgress,
    check_command: str | None,
) -> CliOperationStillRunningError:
    """Report an admitted operation the command stopped waiting for, without claiming its outcome.

    A running operation may still commit, so its effect is unknown unless a
    committed effect was already observed. It is named by the words it is
    served under and the time it started, never by its identity.
    """
    effect = progress.effect
    observed = (
        effect
        if effect is not None and effect in {OperationEffect.UPDATED, OperationEffect.PARTIAL}
        else OperationEffect.UNKNOWN
    )
    words = served_operation_words(definition_id, language=served_words_language())
    return CliOperationStillRunningError(
        operation_id=str(operation_id),
        operation=None if words is None else words[0],
        started_at=progress.started_at or now(),
        effect=observed.value,
        check_command=check_command,
    )
