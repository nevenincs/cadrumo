"""Access resolution for the acts a signed-in person takes on the verified desktop application."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.operations import OperationFrontendProjection
from ..operations.access_resolution import (
    SINGLE_RUN_COMMITTING_PERIOD_INDEPENDENT_DEFINITION_RESULT_PROFILE_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access_profile,
    require_declared_action,
)
from ..operations.models import OperationRequest
from ..operations.profile_guard import ProfileAccessPayload, require_access_request_profile_payload
from .access_errors import ProfileAccessRefusedError


def desktop_person_profile_resolver[PayloadT: ProfileAccessPayload](
    definition_id: str, request_type: type[PayloadT]
) -> Callable[[OperationRequest[BaseModel], OperationAccessContext], ResolvedOperationAccess]:
    """Return the access resolver of one person's act on their own profile."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        """Admit the act only on the desktop, for a person, for the request's own profile."""
        if context.frontend is not OperationFrontendProjection.DESKTOP:
            raise ProfileAccessRefusedError(AccessDenialCode.FRONTEND_DENIED)
        payload = require_access_request_profile_payload(
            request,
            definition_id=definition_id,
            payload_type=request_type,
            access_profile_id=context.profile_id,
        )
        access = SINGLE_RUN_COMMITTING_PERIOD_INDEPENDENT_DEFINITION_RESULT_PROFILE_VALUES_ACCESS
        require_declared_action(context, actions=access.actions)
        return bind_operation_access_profile(
            context, access, profile_id=payload.profile_id, definition_id=request.definition_id, periods=frozenset()
        )

    return resolve
