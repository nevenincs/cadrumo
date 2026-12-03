"""Allowlisted authorization refusal at private-operation and effect boundaries."""

from datetime import datetime

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.sign_in_outcomes import SignInRefusal

from ...core.errors.hierarchy import CadrumoError
from ..operator_actions.models import PreconditionVerdict
from .access_refusal_preconditions import access_refusal_verdict
from .access_refusal_words import access_refusal_message_key


class ProfileAccessRefusedError(CadrumoError):
    """Prevent entry into a protected body without disclosing request operands."""

    def __init__(
        self,
        reason: AccessDenialCode,
        *,
        sign_in: SignInRefusal | None = None,
        holder_operation_id: str | None = None,
        holder_started_at: datetime | None = None,
        holder_releases_by: datetime | None = None,
        recovery_remaining_seconds: int | None = None,
    ) -> None:
        """Carry the current policy's stable refusal code, and the operation that holds a busy subject.

        A session suspended for custody recovery also carries the whole
        seconds left in its recovery window.
        """
        if (
            holder_operation_id is not None or holder_started_at is not None or holder_releases_by is not None
        ) and reason is not AccessDenialCode.SUBJECT_BUSY:
            raise ValueError("only a busy subject names the operation that holds it")
        if recovery_remaining_seconds is not None and reason is not AccessDenialCode.CUSTODY_RECOVERING:
            raise ValueError("only a session suspended for custody recovery carries a recovery window")
        self.reason = reason
        self.sign_in = sign_in
        # Every error context copies public attributes; only a refusal that has a holder names one.
        self._holder_operation_id = holder_operation_id
        self._holder_started_at = holder_started_at
        self._holder_releases_by = holder_releases_by
        self._recovery_remaining_seconds = recovery_remaining_seconds
        super().__init__(translated_message=access_refusal_message_key(reason))

    @property
    def holder_operation_id(self) -> str | None:
        """The unsettled operation that holds a busy subject, when the supervisor named one."""
        return self._holder_operation_id

    @property
    def holder_started_at(self) -> datetime | None:
        """When the operation that holds a busy subject began, when the supervisor named it."""
        return self._holder_started_at

    @property
    def holder_releases_by(self) -> datetime | None:
        """The latest instant the holder frees its subject without anyone acting, when it has one."""
        return self._holder_releases_by

    @property
    def recovery_remaining_seconds(self) -> int | None:
        """Whole seconds left in a suspended session's recovery window, for a ``custody_recovering`` refusal."""
        return self._recovery_remaining_seconds

    @property
    def terminal_precondition_verdict(self) -> PreconditionVerdict:
        """Expose the sign-in door of a repairable session refusal, else a terminal verdict.

        A reason outside the closed refusal vocabulary is refused as terminal.
        """
        try:
            reason = AccessDenialCode(self.reason)
        except ValueError:
            reason = AccessDenialCode.OPERATION_DENIED
        return access_refusal_verdict(reason)
