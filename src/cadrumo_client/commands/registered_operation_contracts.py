"""Typed registered CLI completion, operator review and observed-progress contracts."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from cadrumo.application.operations.events import OperationEventCode
from cadrumo.application.operations.frontend_projection import (
    OperationReviewAvailableInteractionV1,
    OperationReviewProjectionReferenceV1,
)
from cadrumo.application.operations.models import OperationId
from cadrumo.application.operations.schema_identity import OperationSchemaIdentityV1
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition

from ..contracts.operation_access import OperationReply, OperationRequest


@dataclass(slots=True)
class RegisteredOperationProgress:
    """Retain only the observed condition, effect, refusal and start time across transport failures.

    ``started_at`` is when the operation was submitted, then when the runtime
    says it started once an observation names it.
    """

    condition: OperationTerminalCondition | None = None
    effect: OperationEffect | None = None
    refusal_code: str | None = None
    started_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RegisteredOperationCompletion[ResultT: BaseModel]:
    """One registered result and the effect that settled its exact operation."""

    operation_id: OperationId
    projection: ResultT
    effect: OperationEffect
    terminal_condition: OperationTerminalCondition = OperationTerminalCondition.SUCCEEDED
    refusal_code: str | None = None


@dataclass(frozen=True, slots=True)
class RegisteredOperationReviewHandler[ReviewT: BaseModel]:
    """Bind a typed registered review to an explicit operator decision."""

    review_type: type[ReviewT]
    review_schema: OperationSchemaIdentityV1
    response_schema: OperationSchemaIdentityV1
    decide: Callable[[ReviewT], Literal["apply", "reject"] | None]
    reject_reason_code: OperationEventCode | None = None
    validate_reference: Callable[[ReviewT, OperationReviewProjectionReferenceV1], None] | None = None
    present_document: Callable[[Mapping[str, object]], None] | None = None
    claim: (
        Callable[
            [
                OperationReviewAvailableInteractionV1,
                Mapping[str, object],
                UUID,
                UUID,
                Callable[[OperationRequest], OperationReply],
            ],
            OperationReviewAvailableInteractionV1,
        ]
        | None
    ) = None


@dataclass(frozen=True, slots=True)
class RegisteredOperationReviewCompletion[ReviewT: BaseModel]:
    """A detached pending review, without claiming a terminal outcome."""

    operation_id: OperationId
    review: ReviewT
    effect: OperationEffect
