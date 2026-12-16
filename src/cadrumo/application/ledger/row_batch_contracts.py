"""Request and result contracts for the batch forms of one-movement ledger actions.

``ledger.exclude.batch``, ``ledger.link.batch`` and ``ledger.attach.batch`` run
the same action ``ledger.exclude``, ``ledger.link`` and ``ledger.attach`` run,
once per named movement, under one operation. Each row names the movement by
its exact id and the ``modified_at`` the person saw on it; a row whose movement
is gone or changed since is a conflict and is not written, and every other row
answers what the single action did or why it refused.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from .batch_update_contracts import (
    LEDGER_BATCH_UPDATE_MAX_ROW_MESSAGES,
    LedgerBatchCounts,
    LedgerBatchRowCause,
    LedgerBatchRowOutcome,
)
from .removal_receipt_projection import MAX_LEDGER_REMOVAL_RECEIPT_REASON_LENGTH

LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID = "ledger.exclude.batch"
LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID = "ledger.link.batch"
LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID = "ledger.attach.batch"
LedgerRowBatchOperationId = Literal["ledger.exclude.batch", "ledger.link.batch", "ledger.attach.batch"]

LEDGER_ROW_BATCH_MAX_ROWS = 2048
"""The most movements one batch request names: a capacity of the request, not of the ledger."""
LEDGER_ROW_BATCH_MAX_ATTACHMENTS_PER_ROW = 16
"""The most stored attachments one attach row links, so a full batch result stays bounded."""

_TransactionId = Annotated[str, Field(min_length=1, max_length=64)]
_Identifier = Annotated[str, Field(min_length=1, max_length=64)]
_Timestamp = Annotated[str, Field(min_length=1, max_length=64)]
_Actor = Annotated[str, Field(min_length=1, max_length=64)]
_Message = Annotated[str, Field(min_length=1, max_length=2048)]


class _GuardedRow(BaseModel):
    """One movement and the ``modified_at`` the person saw on it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: _TransactionId
    expected_modified_at: _Timestamp

    @field_validator("expected_modified_at")
    @classmethod
    def _aware_instant(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("expected_modified_at must be the movement's ISO-8601 modified_at") from None
        if parsed.tzinfo is None:
            raise ValueError("expected_modified_at must carry its UTC offset")
        return value

    def expected_modified_instant(self) -> datetime:
        """Return the seen ``modified_at`` as an instant."""
        return datetime.fromisoformat(self.expected_modified_at)


class LedgerExcludeBatchRow(_GuardedRow):
    """One movement to mark reviewed and excluded from filing."""


class LedgerLinkBatchRow(_GuardedRow):
    """One movement and the exact id of the stored invoice to link to it."""

    invoice_id: _Identifier


class LedgerAttachBatchRow(_GuardedRow):
    """One movement and the stored evidence to attach to it."""

    purchase_invoice_evidence_id: _Identifier | None = None
    attachment_ids: Annotated[tuple[_Identifier, ...], Field(max_length=LEDGER_ROW_BATCH_MAX_ATTACHMENTS_PER_ROW)] = ()

    @model_validator(mode="after")
    def _names_evidence(self) -> LedgerAttachBatchRow:
        if self.purchase_invoice_evidence_id is None and not self.attachment_ids:
            raise ValueError("an attach row names purchase invoice evidence or at least one attachment")
        return self


def _require_unique_rows[R: _GuardedRow](rows: tuple[R, ...]) -> tuple[R, ...]:
    if len({row.transaction_id for row in rows}) != len(rows):
        raise ValueError("a batch names each movement once")
    return rows


class _RowBatchRequest(BaseModel):
    """Private exact-profile request shared by every batch form.

    ``actor`` is recorded as sent for a person's session; an automation's
    session is recorded under its own session label. ``output_language`` is
    the language the row refusals are said in.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    actor: _Actor | None = None
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE


class LedgerExcludeBatchRequest(_RowBatchRequest):
    """Mark every named movement reviewed and excluded, giving one reason for all of them."""

    rows: Annotated[tuple[LedgerExcludeBatchRow, ...], Field(min_length=1, max_length=LEDGER_ROW_BATCH_MAX_ROWS)]
    reason: str = Field(default="", max_length=MAX_LEDGER_REMOVAL_RECEIPT_REASON_LENGTH)

    @field_validator("rows")
    @classmethod
    def _unique_rows(cls, value: tuple[LedgerExcludeBatchRow, ...]) -> tuple[LedgerExcludeBatchRow, ...]:
        return _require_unique_rows(value)


class LedgerLinkBatchRequest(_RowBatchRequest):
    """Link each named movement to its stored invoice."""

    rows: Annotated[tuple[LedgerLinkBatchRow, ...], Field(min_length=1, max_length=LEDGER_ROW_BATCH_MAX_ROWS)]

    @field_validator("rows")
    @classmethod
    def _unique_rows(cls, value: tuple[LedgerLinkBatchRow, ...]) -> tuple[LedgerLinkBatchRow, ...]:
        return _require_unique_rows(value)


class LedgerAttachBatchRequest(_RowBatchRequest):
    """Attach stored evidence to each named movement."""

    rows: Annotated[tuple[LedgerAttachBatchRow, ...], Field(min_length=1, max_length=LEDGER_ROW_BATCH_MAX_ROWS)]

    @field_validator("rows")
    @classmethod
    def _unique_rows(cls, value: tuple[LedgerAttachBatchRow, ...]) -> tuple[LedgerAttachBatchRow, ...]:
        return _require_unique_rows(value)


LedgerRowBatchRequest = LedgerExcludeBatchRequest | LedgerLinkBatchRequest | LedgerAttachBatchRequest


class LedgerRowBatchRowResult(BaseModel):
    """What the single action did, or why it did not, for one named movement.

    ``modified_at`` is the movement's stamp after the action, or as found when
    nothing was written; ``bucket_event_count`` is how many audit events the
    action recorded for the row.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: _TransactionId
    outcome: LedgerBatchRowOutcome
    cause: LedgerBatchRowCause | None = None
    messages: Annotated[tuple[_Message, ...], Field(max_length=LEDGER_BATCH_UPDATE_MAX_ROW_MESSAGES)] = ()
    modified_at: _Timestamp | None = None
    bucket_event_count: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def _outcome_matches_cause(self) -> LedgerRowBatchRowResult:
        if self.outcome in {"applied", "unchanged"}:
            if self.cause is not None or self.messages or self.modified_at is None:
                raise ValueError("a written or unchanged row carries its stamp and no refusal")
            if (self.outcome == "applied") != bool(self.bucket_event_count):
                raise ValueError("an applied row records events, an unchanged one none")
        else:
            conflict = self.cause in {"changed_since_seen", "not_found"}
            if self.cause is None or conflict != (self.outcome == "conflict"):
                raise ValueError("a refused or conflicting row carries its own kind of cause")
            if self.bucket_event_count:
                raise ValueError("a row that is not written records no event")
        return self


def row_batch_counts(rows: tuple[LedgerRowBatchRowResult, ...]) -> LedgerBatchCounts:
    """Count the rows of each outcome."""
    return LedgerBatchCounts(
        applied=sum(row.outcome == "applied" for row in rows),
        unchanged=sum(row.outcome == "unchanged" for row in rows),
        refused=sum(row.outcome == "refused" for row in rows),
        conflict=sum(row.outcome == "conflict" for row in rows),
    )


class LedgerRowBatchResult(BaseModel):
    """The per-row outcome of one batch form, in request order."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    operation_id: LedgerRowBatchOperationId
    rows: Annotated[tuple[LedgerRowBatchRowResult, ...], Field(min_length=1, max_length=LEDGER_ROW_BATCH_MAX_ROWS)]
    counts: LedgerBatchCounts

    @model_validator(mode="after")
    def _complete_counts(self) -> LedgerRowBatchResult:
        if self.counts != row_batch_counts(self.rows):
            raise ValueError("a batch result counts every row it carries")
        return self


class LedgerRowBatchExecutionResult(BaseModel):
    """Encrypted worker operand holding the exact-profile batch result."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: LedgerRowBatchResult


__all__ = [
    "LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID",
    "LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID",
    "LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID",
    "LEDGER_ROW_BATCH_MAX_ATTACHMENTS_PER_ROW",
    "LEDGER_ROW_BATCH_MAX_ROWS",
    "LedgerAttachBatchRequest",
    "LedgerAttachBatchRow",
    "LedgerExcludeBatchRequest",
    "LedgerExcludeBatchRow",
    "LedgerLinkBatchRequest",
    "LedgerLinkBatchRow",
    "LedgerRowBatchExecutionResult",
    "LedgerRowBatchOperationId",
    "LedgerRowBatchRequest",
    "LedgerRowBatchResult",
    "LedgerRowBatchRowResult",
    "row_batch_counts",
]
