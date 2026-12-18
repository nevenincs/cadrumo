"""A start sent to an operation already settled as refused answers that refusal, never an unknown outcome.

The runtime starts only a created operation. A start for one that already
settled, through ``control`` or through an execute whose keyed submission
replays it, is answered by observing it once: a refused operation's start
names the refusal code and its completion carries the settled result read, so
the agent is never told the effect is unknown. The lease here answers a real
public contract; the handlers, result read and notices under test are the
server's own.
"""

from __future__ import annotations

from typing import Any, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationSubmissionReceiptV1,
)
from cadrumo.core.operations import OperationLifecycle, OperationTerminalCondition
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode
from cadrumo_client.contracts.operation_access import (
    OperationControl,
    OperationObserve,
    OperationRan,
    OperationRun,
    OperationSubmit,
)
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..protocol_contract import UNKNOWN_OUTCOME_MEMBER
from ..runtime_adapter import RuntimeMcpAdapter
from ..server import build_server
from .notices import profile_view_storing_no_language
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_REFUSAL_CODE = "REFUSED_MODELO_LOCAL_OBSERVATION"


class _SettledLease(ObservedClient):
    """A lease over one operation that settled under ``lifecycle``, refused when terminal."""

    def __init__(self, profile_id: UUID, *, lifecycle: OperationLifecycle = OperationLifecycle.TERMINAL) -> None:
        super().__init__(profile_id, auth_registry())
        self.lifecycle = lifecycle
        self.starts: list[OperationControl] = []

    @override
    def operation(self, request: Any, *, deadline: float) -> Any:
        assert deadline > 0
        if isinstance(request, OperationObserve):
            return super().operation(request, deadline=deadline)
        if isinstance(request, OperationControl):
            self.starts.append(request)
            raise FrontendRefusedError(AutomationCustodyCode.INVALID.value)
        assert isinstance(request, OperationSubmit | OperationRun), request
        receipt = OperationSubmissionReceiptV1(operation_id=observed_operation_id(), secret_requirement=None)
        assert isinstance(request, OperationRun)
        return OperationRan(
            request_id=request.request_id,
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            receipt=receipt,
            started=False,
            start_refusal=AutomationCustodyCode.INVALID,
        )

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        refused = self.lifecycle is OperationLifecycle.TERMINAL
        projection = OperationPublicProjectionV1.model_validate(
            settled.projection.model_dump()
            | {
                "lifecycle": self.lifecycle,
                "terminal_condition": OperationTerminalCondition.REFUSED if refused else None,
                "result_ref": None,
                "refusal_ref": _REFUSAL_CODE if refused else None,
            }
        )
        return OperationObservationSuccessV1(projection=projection, event_page=settled.event_page)

    @override
    def read_profile_view(self, page_kinds: tuple[object, ...]) -> Any:
        return profile_view_storing_no_language(page_kinds)


async def _call(lease: _SettledLease, tool: str, arguments: dict[str, object]) -> tuple[bool, dict[str, Any]]:
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool(tool, arguments)
    finally:
        await adapter.close()
    assert called.structured_content is not None
    return called.is_error is True, called.structured_content


def _assert_settled_refusal(reply: dict[str, Any]) -> None:
    assert reply["start"] == {"outcome": "refused", "lifecycle": "terminal", "code": _REFUSAL_CODE}
    assert reply["completion"]["operation_outcome"] == "refused"
    assert reply["completion"]["refusal_code"] == _REFUSAL_CODE
    assert UNKNOWN_OUTCOME_MEMBER not in reply


@pytest.mark.anyio
async def test_a_control_start_of_an_operation_settled_refused_answers_its_refusal() -> None:
    lease = _SettledLease(uuid4())

    _is_error, reply = await _call(lease, "control", {"action": "start", "operation_id": observed_operation_id()})

    assert reply["outcome"] == "reply"
    _assert_settled_refusal(reply)
    assert len(lease.starts) == 1


@pytest.mark.anyio
async def test_an_execute_replaying_a_refused_operation_answers_its_refusal_without_waiting() -> None:
    lease = _SettledLease(uuid4())

    _is_error, executed = await _call(
        lease,
        "execute",
        {
            "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
            "payload": {"kind": "status"},
            "idempotency_key": "replayed-key",
        },
    )

    assert executed["outcome"] == "submitted"
    _assert_settled_refusal(executed)


@pytest.mark.anyio
async def test_a_control_start_refused_for_an_operation_still_created_is_not_answered_as_settled() -> None:
    lease = _SettledLease(uuid4(), lifecycle=OperationLifecycle.CREATED)

    _is_error, reply = await _call(lease, "control", {"action": "start", "operation_id": observed_operation_id()})

    assert "start" not in reply and "completion" not in reply
