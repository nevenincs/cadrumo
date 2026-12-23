"""Ordered, presentation-free event contracts for supervised operations."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.hex import Hex64Str
from ....core.identity.digest import ContentDigest
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.operations import OperationEffect, OperationEventKind
from ....core.operator_progress import OperatorDisplayCode
from ....core.time.utc import validate_utc_aware
from ..events import OperationEventCode, OperationEventSequence, OperationLogSeverity
from ..models import (
    OperationDiagnosticReference,
    OperationIdentity,
    OperationReconciliationOutcome,
    OperationRevision,
    OperationTerminalReceipt,
)


class _OperationEventBase(BaseModel):
    """Identity and ordering shared by every operation event variant."""

    model_config = STRICT_FROZEN_CONFIG

    identity: OperationIdentity
    revision: OperationRevision
    sequence: OperationEventSequence
    timestamp: datetime
    code: OperationEventCode

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_timestamp(self) -> _OperationEventBase:
        validate_utc_aware(self.timestamp)
        return self


class OperationPhaseEvent(_OperationEventBase):
    """Record an operation phase transition at one durable event sequence."""

    kind: Literal[OperationEventKind.PHASE] = OperationEventKind.PHASE
    phase_code: OperationEventCode


class OperationProgressEvent(_OperationEventBase):
    """Record bounded progress for one operation revision.

    ``subject_code`` names the part of the operation the figure belongs to when
    one operation advances several independent subjects in turn, such as one
    setup item after another. ``None`` means the figure covers the operation.
    """

    kind: Literal[OperationEventKind.PROGRESS] = OperationEventKind.PROGRESS
    completed: NonNegativeInt
    total: Annotated[int, Field(gt=0)]
    unit_code: OperationEventCode | None = None
    subject_code: OperationEventCode | None = None

    @model_validator(mode="after")
    def _validate_progress(self) -> OperationProgressEvent:
        if self.completed > self.total:
            raise ValueError("operation progress completed count cannot exceed total")
        return self


class OperationLogRecord(_OperationEventBase):
    """Structured log event carrying no prose or exception payload."""

    kind: Literal[OperationEventKind.LOG] = OperationEventKind.LOG
    severity: OperationLogSeverity
    diagnostic_ref: OperationDiagnosticReference | None = None


class OperationEffectEvent(_OperationEventBase):
    """Record the externally visible effect reached by an operation."""

    kind: Literal[OperationEventKind.EFFECT] = OperationEventKind.EFFECT
    effect: OperationEffect


class OperationNoticeEvent(_OperationEventBase):
    """Stable notice identity; localized message text is a projection.

    ``display_code`` is the one non-identity value a notice may carry: a short
    code the operator compares against another screen, typed so it cannot hold
    free text. ``expires_at`` is set only by a notice that asks the person to
    act outside Cadrumo, and is when that wait ends.
    """

    kind: Literal[OperationEventKind.NOTICE] = OperationEventKind.NOTICE
    notice_code: OperationEventCode
    display_code: OperatorDisplayCode | None = None
    expires_at: datetime | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_expiry(self) -> OperationNoticeEvent:
        if self.expires_at is not None:
            validate_utc_aware(self.expires_at)
        return self


class OperationReconciliationEvent(_OperationEventBase):
    """One credential-free durable classification of startup reconciliation."""

    kind: Literal[OperationEventKind.RECONCILIATION] = OperationEventKind.RECONCILIATION
    outcome: OperationReconciliationOutcome
    lease_evidence_ref: ContentDigest


class OperationDiagnosticEvent(_OperationEventBase):
    """Reference existing redacted diagnostics without duplicating capture."""

    kind: Literal[OperationEventKind.DIAGNOSTIC] = OperationEventKind.DIAGNOSTIC
    diagnostic_ref: OperationDiagnosticReference


class OperationInteractionEvent(_OperationEventBase):
    """Safe lifecycle fact that identifies a pending or consumed interaction."""

    kind: Literal[OperationEventKind.INTERACTION] = OperationEventKind.INTERACTION
    interaction_id: Hex64Str


class OperationTerminalEvent(_OperationEventBase):
    """Record the terminal receipt that settles an operation."""

    kind: Literal[OperationEventKind.TERMINAL] = OperationEventKind.TERMINAL
    receipt: OperationTerminalReceipt

    @model_validator(mode="after")
    def _validate_receipt(self) -> OperationTerminalEvent:
        if self.receipt.identity != self.identity:
            raise ValueError("terminal event receipt identity does not match event")
        if self.receipt.revision != self.revision:
            raise ValueError("terminal event receipt revision does not match event")
        if self.receipt.settled_at != self.timestamp:
            raise ValueError("terminal event timestamp must equal receipt settlement time")
        return self


type OperationEvent = Annotated[
    OperationPhaseEvent
    | OperationProgressEvent
    | OperationLogRecord
    | OperationEffectEvent
    | OperationNoticeEvent
    | OperationReconciliationEvent
    | OperationDiagnosticEvent
    | OperationInteractionEvent
    | OperationTerminalEvent,
    Field(discriminator="kind"),
]

__all__ = [
    "OperationDiagnosticEvent",
    "OperationEffectEvent",
    "OperationEvent",
    "OperationInteractionEvent",
    "OperationLogRecord",
    "OperationNoticeEvent",
    "OperationPhaseEvent",
    "OperationProgressEvent",
    "OperationReconciliationEvent",
    "OperationTerminalEvent",
]
