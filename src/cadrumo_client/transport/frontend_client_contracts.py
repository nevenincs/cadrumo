"""Typed frontend refusals and complete one-revision profile view collections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import ValidationError

from cadrumo.core.errors.hierarchy import CadrumoError
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.operations import OperationEffect
from cadrumo.core.request_faults import RequestFault, request_faults_text
from cadrumo.domain.user_profile.values import ProfileSetupState

from ..contracts.access_refusals import AccessDenialCode
from ..contracts.contracts import RefusalCode, RefusalError
from ..contracts.sign_in_outcomes import SignInRefusal

if TYPE_CHECKING:
    from cadrumo.application.user_profile.view_operation import (
        ProfileViewItem,
        ProfileViewOperationProjection,
        ProfileViewPageKind,
    )


_TIMEOUT_REFUSAL_LOCALE_KEY = "errors.refused.refused_runtime_timeout"
_BUSY_REFUSAL_LOCALE_KEY = "errors.refused.profile_access_subject_busy"
_BUSY_HOLDER_REFUSAL_LOCALE_KEY = "errors.refused.refused_runtime_subject_busy_holder"
_BUSY_BOUND_REFUSAL_LOCALE_KEY = "errors.refused.refused_runtime_subject_busy_bound"


def _refusal_locale_key(
    code: str, holder_operation_id: str | None, holder_started_at: datetime | None, holder_releases_by: datetime | None
) -> str | None:
    """The catalogue sentence for the two refusals an operator meets while an act is in flight, or ``None``.

    A timeout leaves the act's effect unknown and a busy subject names the
    operation that holds it, so neither is shown as its bare token.
    """
    if code == RefusalCode.TIMEOUT.value:
        return _TIMEOUT_REFUSAL_LOCALE_KEY
    if code == AccessDenialCode.SUBJECT_BUSY.value:
        if holder_operation_id is None or holder_started_at is None:
            return _BUSY_REFUSAL_LOCALE_KEY
        return _BUSY_HOLDER_REFUSAL_LOCALE_KEY if holder_releases_by is None else _BUSY_BOUND_REFUSAL_LOCALE_KEY
    return None


class FrontendRefusedError(CadrumoError):
    """A safe, typed application refusal from the installed runtime."""

    def __init__(
        self,
        code: str,
        *,
        sign_in: SignInRefusal | None = None,
        custody_transaction_id: UUID | None = None,
        request_faults: tuple[RequestFault, ...] = (),
        holder_operation_id: str | None = None,
        holder_started_at: datetime | None = None,
        holder_releases_by: datetime | None = None,
    ) -> None:
        """Retain an allowlisted refusal code and the reasons the runtime returned with it.

        ``request_faults`` are the reasons an operation's request was refused
        as invalid, in the validators' own messages, when the runtime returned
        them. ``holder_operation_id`` names the unsettled operation that holds
        a busy subject, so the person can follow, resume or report it.
        """
        self.reason = code
        self.sign_in = sign_in
        self.request_faults = request_faults
        # Every error context copies public attributes; only a refusal that has a holder names one.
        self._holder_operation_id = holder_operation_id
        self._holder_started_at = holder_started_at
        self._holder_releases_by = holder_releases_by
        context: dict[str, object] = {"reason": code}
        if holder_operation_id is not None:
            context["holder_operation_id"] = holder_operation_id
        if holder_started_at is not None:
            context["holder_started_at"] = holder_started_at.isoformat()
        if holder_releases_by is not None:
            context["holder_releases_by"] = holder_releases_by.isoformat()
        if request_faults:
            context["request_faults"] = request_faults_text(request_faults)
        if custody_transaction_id is not None:
            context["transaction_id"] = str(custody_transaction_id)
        if sign_in is not None:
            context["sign_in_reason"] = sign_in.reason
            if sign_in.binding is not None:
                context["sign_in_binding"] = sign_in.binding
            if sign_in.remaining_seconds is not None:
                context["seconds"] = sign_in.remaining_seconds
        super().__init__(
            code,
            context=context,
            translated_message=_refusal_locale_key(code, holder_operation_id, holder_started_at, holder_releases_by),
        )

    @property
    def holder_operation_id(self) -> str | None:
        """The unsettled operation that holds a busy subject, when the runtime named one."""
        return self._holder_operation_id

    @property
    def holder_started_at(self) -> datetime | None:
        """When the operation holding a busy subject began, when the runtime said."""
        return self._holder_started_at

    @property
    def holder_releases_by(self) -> datetime | None:
        """The latest instant the holder's bound frees a busy subject, when the runtime said."""
        return self._holder_releases_by


class CustodyRecoveringError(FrontendRefusedError):
    """The profile's worker was lost and this session waits, granting nothing, for custody to recover.

    The identical request can succeed once the session is signed in again on
    the same connection within the recovery window, so it may be repeated.
    """

    def __init__(self, *, remaining_seconds: int | None) -> None:
        """Retain the whole seconds left in the recovery window, when the runtime said."""
        super().__init__(AccessDenialCode.CUSTODY_RECOVERING.value)
        self.remaining_seconds = remaining_seconds
        if remaining_seconds is not None and self.context is not None:
            self.context["seconds"] = remaining_seconds


class CustodyRecoveringEffectUnknownError(FrontendRefusedError):
    """The profile's worker was lost while it served a change this request carried.

    The session waits for custody to recover, as for
    :class:`CustodyRecoveringError`, but the change may already have taken
    effect: its outcome is unknown, so the request is not to be repeated as it
    stands. Once the session is back, observe the named operation, or the
    subject it changes, before asking again.
    """

    def __init__(self, *, remaining_seconds: int | None, operation_id: str | None) -> None:
        """Retain the recovery window and the operation whose change has an unknown effect, when named."""
        super().__init__(AccessDenialCode.CUSTODY_RECOVERING.value)
        self.remaining_seconds = remaining_seconds
        self.operation_id = operation_id
        if self.context is not None:
            self.context["effect"] = OperationEffect.UNKNOWN.value
            if remaining_seconds is not None:
                self.context["seconds"] = remaining_seconds
            if operation_id is not None:
                self.context["operation_id"] = operation_id


def frontend_refusal(
    code: str,
    *,
    sign_in: SignInRefusal | None = None,
    request_faults: tuple[RequestFault, ...] = (),
    holder_operation_id: str | None = None,
    holder_started_at: datetime | None = None,
    holder_releases_by: datetime | None = None,
    recovery_remaining_seconds: int | None = None,
    effect: OperationEffect | None = None,
    operation_id: str | None = None,
) -> FrontendRefusedError:
    """Return the typed refusal for a runtime denial: a recovering session's carries its remaining window.

    A change the lost worker was serving when the session began recovering
    has an unknown effect, and its refusal is never the retryable one.
    """
    if code == AccessDenialCode.CUSTODY_RECOVERING.value:
        if effect is OperationEffect.UNKNOWN:
            return CustodyRecoveringEffectUnknownError(
                remaining_seconds=recovery_remaining_seconds, operation_id=operation_id
            )
        return CustodyRecoveringError(remaining_seconds=recovery_remaining_seconds)
    return FrontendRefusedError(
        code,
        sign_in=sign_in,
        request_faults=request_faults,
        holder_operation_id=holder_operation_id,
        holder_started_at=holder_started_at,
        holder_releases_by=holder_releases_by,
    )


def frontend_failure_code(error: Exception) -> str:
    """Return the public code for a failed frontend exchange.

    Typed runtime and application refusals keep their own code, a reply that
    fails its contract is an invalid frame, and any other failure leaves the
    runtime unavailable without exposing its private diagnostic.
    """
    if isinstance(error, FrontendRefusedError):
        return error.reason
    if isinstance(error, RefusalError):
        return error.reason.value
    if isinstance(error, ValidationError):
        return RefusalCode.INVALID_FRAME.value
    return RefusalCode.UNAVAILABLE.value


@dataclass(frozen=True, slots=True)
class ProfileViewCollection:
    """Only complete page streams from one exact encrypted profile revision."""

    profile_id: UUID
    record_revision: int
    content_digest: ContentDigest
    setup_state: ProfileSetupState
    schema_version: int
    valid: bool
    page_kinds: tuple[ProfileViewPageKind, ...]
    pages: tuple[ProfileViewOperationProjection, ...]

    def items(self, kind: ProfileViewPageKind) -> tuple[ProfileViewItem, ...]:
        """Return the ordered items of one fully collected requested stream."""
        if kind not in self.page_kinds:
            raise ValueError("profile view stream was not requested")
        return tuple(item for page in self.pages if page.page_kind is kind for item in page.items)
