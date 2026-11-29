"""Exact-profile authority for acquiring the profile's AEAT session, and its bounded result.

The person's sign-in to the profile is the authority: acquiring the profile's
AEAT session with the access method the person configured authenticates no
agent and administers no access, so an agent inside that profile may start it.
Every secret it uses is the stored one the person entered in the access
editor; the request carries none.
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability, DisclosureCategory

from ...core.operations import (
    EFFECTS_OF_A_SUCCEEDED_RECEIPT,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ..operations.access_resolution import (
    SINGLE_RUN_COMMITTING_ACTIONS,
    OperationAccessContext,
    OperationAccessProfile,
    OperationPeriodScope,
    OperationResultSchemaPin,
    ResolvedOperationAccess,
    bind_operation_access_profile,
    require_declared_action,
)
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..user_profile.access_errors import ProfileAccessRefusedError
from .operation_definitions import AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID, AuthSessionAcquireOperationRequest
from .operator_results import AuthLoginResult

AUTH_SESSION_ACQUIRE_RESULT_SCHEMA_ID = AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID + ".result"

_SESSION_ACQUIRE_ACCESS = OperationAccessProfile(
    actions=SINGLE_RUN_COMMITTING_ACTIONS,
    observed_by=frozenset({AccessAction.OBSERVE}),
    result_categories=frozenset({DisclosureCategory.PROFILE_VALUES}),
    result_schema=OperationResultSchemaPin.DEFINITION_RESULT,
    period_scope=OperationPeriodScope.PERIOD_INDEPENDENT,
    requires_human=False,
    provider=Availability.NOT_REQUIRED,
)
"""One committing run over the accessing profile, open to an agent inside the signed-in profile.

It reaches the network and writes the profile's session custody, so the
admitted scope's network and record-change ceilings decide it, as they decide
a live capture.
"""


class AuthSessionAcquireOperationProjection(BaseModel):
    """The exact profile and provider outcome, without provider session material."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    profile_id: UUID
    result: AuthLoginResult


def resolve_auth_session_acquire_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Bind one committing run over exactly the accessing profile, at execution, publication and release.

    Another definition or payload class is unavailable; a subject of another profile is a mismatch.
    """
    if (
        request.definition_id != AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID
        or type(request.payload) is not AuthSessionAcquireOperationRequest
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    if request.subject_ref != profile_operation_subject(str(context.profile_id)):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    require_declared_action(context, actions=_SESSION_ACQUIRE_ACCESS.actions)
    return bind_operation_access_profile(
        context,
        _SESSION_ACQUIRE_ACCESS,
        profile_id=context.profile_id,
        definition_id=request.definition_id,
        periods=frozenset(),
    )


def project_auth_session_acquire_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Project only a verified login whose successful receipt identifies its profile."""
    if (
        type(result) is not AuthLoginResult
        or receipt.identity.definition_id != AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID
        or receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.effect not in EFFECTS_OF_A_SUCCEEDED_RECEIPT
    ):
        raise ValueError("invalid provider login result")
    try:
        profile_id = UUID(receipt.identity.subject_ref.removeprefix("profile:"))
    except ValueError:
        raise ValueError("invalid provider login subject") from None
    if receipt.identity.subject_ref != profile_operation_subject(str(profile_id)):
        raise ValueError("invalid provider login subject")
    validated = AuthLoginResult.model_validate_json(result.model_dump_json(), strict=True)
    if not validated.authenticated or validated.removed_sessions < 0:
        raise ValueError("invalid verified provider login")
    return AuthSessionAcquireOperationProjection(profile_id=profile_id, result=validated)
