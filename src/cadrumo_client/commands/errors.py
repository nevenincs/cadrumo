"""Errors shared by command frontends at their operator boundary."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import override

from pydantic import BaseModel, ValidationError

from cadrumo.application.operator_actions.models import PreconditionVerdict
from cadrumo.core.errors.failure_report import log_boundary_failure, raising_product_frame
from cadrumo.core.errors.hierarchy import CadrumoError, RecordedRegisteredError
from cadrumo.core.errors.record_fault import internal_record_fault_context
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition

from ..contracts.contracts import RefusalError


class CliRefusedBoundaryError(CadrumoError):
    """Refuse a command without exposing a success-shaped JSON result."""


#: The refusal reason a stale operation contract carries, apart from a malformed frame.
OPERATION_CONTRACT_STALE_REASON = "operation_contract_stale"


class CliOperationContractStaleError(CliRefusedBoundaryError):
    """Refuse an operation whose runtime contract differs from the command's typed models.

    The runtime answered with a well-formed contract for the requested
    operation, but its schemas or secret and operand requirements are not the
    ones this command was built against, so one side is out of date. Nothing
    was submitted. Only the public operation ID and the differing contract
    field are named; no payload or schema content is carried.
    """

    def __init__(self, *, definition_id: str, field: str) -> None:
        """Name the operation and the first contract field that differs."""
        super().__init__(
            translated_message="errors.refused.refused_cli_operation_contract_stale",
            context={
                "reason": OPERATION_CONTRACT_STALE_REASON,
                "operation": definition_id,
                "field": field,
                "effect": "none",
            },
        )


class CliUnexpectedBoundaryError(CadrumoError):
    """Wrap an unexpected callback exception without exposing its message."""

    def __init__(self, error: Exception) -> None:
        """Wrap the unexpected exception with its product-owned origin."""
        super().__init__(
            translated_message="errors.internal.internal_cli_unexpected_boundary",
            context={"exception_type": type(error).__name__, "raised_at": _raising_product_frame(error)},
        )
        self.original_exception = error


def _raising_product_frame(error: BaseException) -> str:
    return raising_product_frame(error) or "unknown"


def boundary_failure_level(error: BaseException) -> int:
    """Return the log level for a failure a frontend ends its command with.

    Internal faults, local-runtime transport refusals and a stale operation
    contract are errors: the runtime could not be used at all. A registered refusal that changed nothing,
    such as a signed-out session or a failed readiness gate, is an expected
    outcome of the profile's state and is informational. A refusal that
    carries an applied, partial or unknown effect, or a settlement other than
    ``REFUSED``, and any other registered category, is a warning.
    """
    from cadrumo.core.errors.error_codes import ErrorCategory, get_registered_error_code

    seen: set[int] = set()
    link: BaseException | None = error
    while link is not None and id(link) not in seen:
        if isinstance(link, RefusalError | CliOperationContractStaleError):
            return logging.ERROR
        seen.add(id(link))
        link = link.__cause__ or link.__context__
    try:
        category = get_registered_error_code(error).category
    except Exception:
        return logging.ERROR
    if category is ErrorCategory.INTERNAL:
        return logging.ERROR
    if category is ErrorCategory.REFUSED and _refusal_changed_nothing(error):
        return logging.INFO
    return logging.WARNING


def _refusal_changed_nothing(error: BaseException) -> bool:
    """Read the settled condition and effect a refusal carries; absent facts mean nothing was attempted."""
    context = error.context if isinstance(error, CadrumoError) else None
    if not isinstance(context, Mapping):
        return True
    try:
        condition = context.get("terminal_condition")
        if condition is not None and OperationTerminalCondition(condition) is not OperationTerminalCondition.REFUSED:
            return False
        effect = context.get("effect")
        return effect is None or OperationEffect(effect) is OperationEffect.NONE
    except ValueError:
        return False


def log_cli_boundary_failure(boundary: str, error: BaseException, *, durable: bool = True) -> str:
    """Log a failure a command frontend is about to render, returning its correlation id.

    The level comes from :func:`boundary_failure_level`. ``durable=False`` is
    for a refusal raised before any command ran, which must not configure
    process state just to be logged. The record stays off stderr, which
    carries the error document.
    """
    from cadrumo.core.logging import get_logger

    return log_boundary_failure(
        get_logger(__name__),
        boundary,
        error,
        level=boundary_failure_level(error),
        operator_document=True,
        durable=durable,
    )


class CliOutboundPayloadBoundaryError(CadrumoError):
    """Mark a typed outbound payload that failed its own validation."""

    def __init__(self, error: ValidationError, *, record: type[BaseModel] | None = None) -> None:
        """Wrap an invalid outbound record with its safe validation context."""
        super().__init__(
            translated_message="errors.internal.cli_outbound_payload_boundary",
            context=internal_record_fault_context(error, record=record),
        )
        self.original_exception = error


class CliRecordedOperationError(CliRefusedBoundaryError, RecordedRegisteredError):
    """Preserve the registered public failure detail and its optional verdict."""

    def __init__(
        self,
        registered_code: str,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_verdict: PreconditionVerdict | None = None,
    ) -> None:
        """Retain the registered failure context and optional precondition result."""
        super().__init__(
            registered_code,
            context=context,
            translated_message=translated_message,
            precondition_verdict=precondition_verdict,
        )

    @property
    @override
    def terminal_precondition_verdict(self) -> PreconditionVerdict | None:
        """Return the terminal precondition result, if one was recorded."""
        verdict = self._terminal_precondition_verdict
        return verdict if isinstance(verdict, PreconditionVerdict) else None

    @terminal_precondition_verdict.setter
    @override
    def terminal_precondition_verdict(self, verdict: PreconditionVerdict | None) -> None:
        """Attach a follow-up verdict while retaining this recorded failure."""
        self._terminal_precondition_verdict = verdict


def attach_cli_policy_verdict[ErrorT: Exception](error: ErrorT, *, verdict: PreconditionVerdict) -> ErrorT:
    """Attach one typed policy verdict while preserving the concrete error."""
    attribute = "terminal_precondition_verdict"
    setattr(error, attribute, verdict)
    return error


class CliOperationStillRunningError(CadrumoError):
    """Retain an admitted operation whose final effect is not yet known.

    The message names the operation by the words it is served under and the
    local time it started, never by its identity: ``operation`` is ``None``
    only for an act no catalogue words. The identity stays in the context for
    a reader that checks the run.
    """

    def __init__(
        self,
        *,
        operation_id: str,
        operation: str | None,
        started_at: datetime,
        effect: str,
        check_command: str | None = None,
    ) -> None:
        """Record an admitted operation whose final effect is still unknown."""
        context: dict[str, object] = {
            "operation_id": operation_id,
            "started": started_words(started_at),
            "effect": effect,
        }
        if operation is not None:
            context["operation"] = operation
        if check_command is not None:
            context["check_command"] = check_command
        super().__init__(
            translated_message=(
                "errors.locked.locked_cli_operation_still_running"
                if operation is not None
                else "errors.locked.locked_cli_operation_still_running_unnamed"
            ),
            context=context,
        )


def started_words(started_at: datetime) -> str:
    """Say when an operation started, in this computer's local time and the command's language."""
    local = started_at.astimezone()
    return tr(
        "errors.locked.operation_started_at",
        year=f"{local.year:04d}",
        month=f"{local.month:02d}",
        day=f"{local.day:02d}",
        hour=f"{local.hour:02d}",
        minute=f"{local.minute:02d}",
    )


class CliOperationReplyUnreadableError(CadrumoError):
    """An operation that settled with an effect, or a possible one, whose reply its command could not read.

    The effect stands, so this is neither a refusal nor an invitation to retry:
    the message says what was kept and that the result is to be checked first.
    """

    def __init__(self, *, operation_id: str, effect: str, terminal_condition: str) -> None:
        """Name the operation and the effect it reported; an unknown effect may still have committed."""
        context: dict[str, object] = {
            "operation_id": operation_id,
            "effect": effect,
            "terminal_condition": terminal_condition,
        }
        super().__init__(
            translated_message=(
                "errors.error.error_cli_operation_reply_unreadable_effect_unknown"
                if effect == "unknown"
                else "errors.error.error_cli_operation_reply_unreadable"
            ),
            context=context,
        )


__all__ = [
    "OPERATION_CONTRACT_STALE_REASON",
    "CliOperationContractStaleError",
    "CliOperationReplyUnreadableError",
    "CliOperationStillRunningError",
    "CliOutboundPayloadBoundaryError",
    "CliRecordedOperationError",
    "CliRefusedBoundaryError",
    "CliUnexpectedBoundaryError",
    "attach_cli_policy_verdict",
    "boundary_failure_level",
    "log_cli_boundary_failure",
]
