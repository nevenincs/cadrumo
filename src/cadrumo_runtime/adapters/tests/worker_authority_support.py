"""A worker authority that refuses every automation and approval door a test does not exercise."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext

from pydantic import SecretBytes

from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.automation_enrollment import EnrollmentTransition
from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...contracts.worker_authorization import (
    WorkerAuthorizationRequest,
    WorkerAutomationInventoryAllowed,
    WorkerAutomationInventoryRequest,
)
from ...contracts.worker_enrollment import WorkerApprovalPublication, WorkerApprovalRequest


class UnavailableApprovalAuthority:
    """Refuse automation inventory and the approval phases as unavailable."""

    def retirement_sequence(self) -> int:
        """No session of this owner is ever ended."""
        return 0

    def commit_body(self) -> AbstractContextManager[None]:
        """No other act of this owner waits for a commit body."""
        return nullcontext()

    def automation_inventory(
        self, request: WorkerAutomationInventoryRequest
    ) -> AbstractContextManager[WorkerAutomationInventoryAllowed]:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)

    def approval_preflight(self, request: WorkerApprovalRequest) -> None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)

    def approval_phase(self, request: WorkerApprovalRequest, password: SecretBytes | None) -> bool | None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)

    def approval_publication(
        self, authority: WorkerAuthorizationRequest, command: WorkerApprovalPublication
    ) -> EnrollmentTransition | None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
