"""Canonical application errors for supervised operations."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from ...core.errors.hierarchy import CadrumoError, CoreValidationError, InternalInvariantError

if TYPE_CHECKING:
    from .persistence.journal import OperationPersistedSnapshot


class OperationDeclarationError(CoreValidationError):
    """An executor attempted behavior outside its registered declaration."""


class OperationContractStaleError(InternalInvariantError):
    """The composed operation group no longer reproduces the shipped contract manifest.

    Only the named operation's group is affected: the manifest is not
    regenerated until the next build, so every later lookup in that group fails
    the same way while the rest of the registry keeps answering.
    """


class OperationExecutorReturnedNoResultError(InternalInvariantError):
    """An executor returned no result while its operation was neither suspended nor stopped.

    Returning ``None`` is only meaningful when the executor published a pending
    interaction or external wait, or acknowledged a cancellation. Any other
    ``None`` leaves nothing that could ever settle the operation, so the
    supervisor settles it as failed with this code instead of leaving it running.
    """

    def __init__(self) -> None:
        """Carry no executor detail; the registered code is the whole report."""
        super().__init__(translated_message="errors.internal.internal_operation_executor_returned_no_result")


class OperationIdempotencyKeySpentError(CadrumoError):
    """An idempotency key names an operation recorded under a contract this build no longer has.

    The key's operation stands as it was recorded and can be neither resumed
    nor read here, so the submission is refused with nothing written: running
    it again under the same key could repeat what that operation did.
    """

    def __init__(self, operation_id: str) -> None:
        """Name the operation the key was spent on, so its effects can be looked up."""
        super().__init__(
            translated_message="errors.refused.refused_operation_idempotency_key_spent",
            context={"operation_id": operation_id},
        )


class OperationSubjectBusyError(CadrumoError):
    """Another operation of the same definition still owns this subject.

    A submission is refused while the definition-and-subject conflict lease
    belongs to an operation that has not settled -- one still running, or one
    whose owner lapsed and awaits recovery. The refusal's message names nothing
    about the holder; ``holder_operation_id`` is kept for the runtime's own log,
    so an operator can find and recover a holder that will not settle by itself.
    """

    def __init__(
        self,
        holder_operation_id: str | None = None,
        *,
        holder_started_at: datetime | None = None,
        holder_releases_by: datetime | None = None,
    ) -> None:
        """Refuse without naming the holder in the message.

        ``holder_started_at`` is when the holder began and ``holder_releases_by``
        the latest instant its subject is freed without anyone acting: the end of
        its stall bound, or of its lease while it is unstarted. ``None`` when the
        holder's definition declares neither.
        """
        self.holder_operation_id = holder_operation_id
        self.holder_started_at = holder_started_at
        self.holder_releases_by = holder_releases_by
        super().__init__("another operation still owns this definition subject")


class OperationUnsettledError(InternalInvariantError):
    """Supervised execution stopped without reaching a settlement it could commit.

    ``snapshot`` is the journal's state when the failure was observed; the
    stopping error is chained as the cause. The operation is left for owner
    recovery rather than settled with a claim the supervisor cannot prove.
    """

    def __init__(self, snapshot: OperationPersistedSnapshot) -> None:
        """Carry the durable state a waiter reads instead of a bare task failure."""
        super().__init__(
            translated_message="errors.internal.internal_operation_unsettled",
            context={
                "operation_id": snapshot.identity.operation_id,
                "lifecycle": snapshot.lifecycle.value,
                "revision": snapshot.revision,
            },
        )
        self.snapshot = snapshot


__all__ = [
    "OperationContractStaleError",
    "OperationDeclarationError",
    "OperationExecutorReturnedNoResultError",
    "OperationIdempotencyKeySpentError",
    "OperationSubjectBusyError",
    "OperationUnsettledError",
]
