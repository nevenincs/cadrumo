"""An execute whose submission names an operation that already ran is waited on, not left unknown.

A replayed submission returns the receipt of the operation the first call
created, and that operation is no longer ``created``, so the runtime refuses
to start it again. The server then observes it once: an operation that has
already left ``created`` was started before, and its settled result is read
as for one started now. The lease here answers the replayed submission, the
refused start and an observation of the settled operation of a real public
contract; the execute handler, result read and notices under test are the
server's own.
"""

from __future__ import annotations

from typing import Any, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationSubmissionReceiptV1,
)
from cadrumo.core.operations import OperationLifecycle
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.operation_access import (
    OperationControl,
    OperationObserve,
    OperationRan,
    OperationRun,
    OperationSubmit,
    OperationSubmitted,
)
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..protocol_contract import UNKNOWN_OUTCOME_MEMBER
from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice
from ..server import build_server
from .notices import default_notice, profile_view_storing_no_language
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


class _ReplayedLease(ObservedClient):
    """A lease that answers every submission with the receipt of one operation that already settled."""

    def __init__(
        self,
        profile_id: UUID,
        *,
        lifecycle: OperationLifecycle = OperationLifecycle.TERMINAL,
        start_refusal: AutomationCustodyCode | AccessDenialCode = AutomationCustodyCode.INVALID,
        observe_refusal: AccessDenialCode | None = None,
    ) -> None:
        super().__init__(profile_id, auth_registry())
        self.lifecycle = lifecycle
        # The supervisor starts only a created operation.
        self.start_refusal = start_refusal
        self.observe_refusal = observe_refusal
        self.starts: list[OperationControl] = []

    @override
    def operation(self, request: Any, *, deadline: float) -> Any:
        assert deadline > 0
        if isinstance(request, OperationObserve):
            if self.observe_refusal is not None:
                raise FrontendRefusedError(self.observe_refusal.value)
            return super().operation(request, deadline=deadline)
        if isinstance(request, OperationControl):
            self.starts.append(request)
            raise FrontendRefusedError(self.start_refusal.value)
        assert isinstance(request, OperationSubmit | OperationRun), request
        receipt = OperationSubmissionReceiptV1(operation_id=observed_operation_id(), secret_requirement=None)
        boot, connection = uuid4(), uuid4()
        if isinstance(request, OperationRun):
            return OperationRan(
                request_id=request.request_id,
                runtime_boot_id=boot,
                connection_id=connection,
                receipt=receipt,
                started=False,
                start_refusal=self.start_refusal,
            )
        return OperationSubmitted(
            request_id=request.request_id, runtime_boot_id=boot, connection_id=connection, receipt=receipt
        )

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        if self.lifecycle is OperationLifecycle.TERMINAL:
            return settled
        projection = settled.projection.model_copy(
            update={"lifecycle": self.lifecycle, "terminal_condition": None, "result_ref": None}
        )
        return OperationObservationSuccessV1(projection=projection, event_page=settled.event_page)

    @override
    def read_profile_view(self, page_kinds: tuple[object, ...]) -> Any:
        return profile_view_storing_no_language(page_kinds)


async def _execute(lease: _ReplayedLease, *, keyed: bool = True) -> tuple[bool, dict[str, Any]]:
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    arguments: dict[str, Any] = {
        "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
        "payload": {"kind": "status"},
        "wait_seconds": 5,
    }
    if keyed:
        arguments["idempotency_key"] = "replayed-key"
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool("execute", arguments)
    finally:
        await adapter.close()
    assert called.structured_content is not None
    return called.is_error is True, called.structured_content


@pytest.mark.anyio
async def test_a_replayed_submission_of_a_settled_operation_reads_its_result_and_is_not_unknown() -> None:
    lease = _ReplayedLease(uuid4())

    is_error, executed = await _execute(lease)

    assert executed["outcome"] == "submitted" and is_error is False
    assert executed["receipt"]["operation_id"] == observed_operation_id()
    assert executed["start"] == {"outcome": "already_started", "lifecycle": "terminal"}
    assert executed["completion"]["outcome"] == "reply"
    assert executed["completion"]["operation_outcome"] == "succeeded"
    assert UNKNOWN_OUTCOME_MEMBER not in executed
    assert len(lease.starts) <= 1
    assert executed["replayed"] == default_notice(McpNotice.IDEMPOTENCY_KEY_SPENT, operation_id=observed_operation_id())


@pytest.mark.anyio
async def test_an_operation_started_before_under_no_key_is_not_called_a_spent_key() -> None:
    lease = _ReplayedLease(uuid4())

    _, executed = await _execute(lease, keyed=False)

    assert executed["start"] == {"outcome": "already_started", "lifecycle": "terminal"}
    assert "replayed" not in executed


@pytest.mark.anyio
async def test_a_start_refused_for_an_operation_still_created_stays_unresolved() -> None:
    lease = _ReplayedLease(uuid4(), lifecycle=OperationLifecycle.CREATED)

    is_error, executed = await _execute(lease)

    assert executed["outcome"] == "submitted" and is_error is False
    assert executed["start"]["outcome"] == "unresolved"
    assert "completion" not in executed
    assert UNKNOWN_OUTCOME_MEMBER in executed
    assert "replayed" not in executed


@pytest.mark.anyio
async def test_a_key_spent_on_an_operation_another_authority_admitted_says_so_and_is_not_unknown() -> None:
    unavailable = AccessDenialCode.OPERATION_UNAVAILABLE
    lease = _ReplayedLease(uuid4(), start_refusal=unavailable, observe_refusal=unavailable)

    _, executed = await _execute(lease)

    assert executed["start"] == {"outcome": "refused", "code": "operation_unavailable"}
    assert UNKNOWN_OUTCOME_MEMBER not in executed
    assert executed["replayed"] == default_notice(
        McpNotice.IDEMPOTENCY_KEY_SPENT_UNREADABLE, operation_id=observed_operation_id()
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("start_refusal", "keyed"), [(AccessDenialCode.OPERATION_UNAVAILABLE, False), (AutomationCustodyCode.INVALID, True)]
)
async def test_an_unreadable_operation_is_a_spent_key_only_when_keyed_and_not_startable(
    start_refusal: AutomationCustodyCode | AccessDenialCode, keyed: bool
) -> None:
    lease = _ReplayedLease(uuid4(), start_refusal=start_refusal, observe_refusal=AccessDenialCode.OPERATION_UNAVAILABLE)

    _, executed = await _execute(lease, keyed=keyed)

    assert executed["start"]["outcome"] == "unresolved"
    assert UNKNOWN_OUTCOME_MEMBER in executed
    assert "replayed" not in executed
