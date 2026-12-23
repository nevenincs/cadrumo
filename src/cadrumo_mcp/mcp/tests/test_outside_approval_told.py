"""An agent is told at once that an AEAT sign-in waits for the person, with the code to match and the deadline.

The approval is given in the Cl@ve app, so nothing the agent sends answers
it: the reply names it in the projection and says what to tell the person.
The lease here answers with the shipped contract of the AEAT sign-in and a
projection that starts to wait after the first observation; the execute and
observe handlers and the notices under test are the server's own.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import Timer
from typing import Any, cast, override
from uuid import UUID, uuid4

import pytest

from cadrumo.application.auth.operation_definitions import AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID
from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
from cadrumo.application.operations.frontend_projection import OperationOutsideApprovalV1, OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationSubmissionReceiptV1,
)
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1
from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from cadrumo.core.operations import OperationLifecycle
from cadrumo_client.contracts.operation_access import OperationObserve, OperationRan, OperationRun
from cadrumo_client.transport.frontend_client import FrontendClient

from ..protocol_contract import TELL_PERSON_MEMBER, outside_approval_words
from ..runtime_adapter import RuntimeMcpAdapter
from ..server import build_server
from .notices import profile_view_storing_no_language
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

# The date is the day the test runs; only the time of day is fixed.
_EXPIRES_AT = datetime.now(UTC).replace(hour=10, minute=20, second=17, microsecond=0)
_APPROVAL = OperationOutsideApprovalV1(
    notice_code="auth.clave-movil.approval-pending", display_code="YLL", expires_at=_EXPIRES_AT
)
_WAIT_SECONDS = 5


class _SigningInLease(ObservedClient):
    """A lease whose running sign-in asks for the approval shortly after the first observation."""

    def __init__(self, profile_id: UUID, *, approval: OperationOutsideApprovalV1 | None = None) -> None:
        super().__init__(profile_id, auth_registry())
        entries = {entry.contract.definition_id: entry for entry in load_operation_contract_manifest().operations}
        self.description = entries[AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID].description
        self.approval = approval
        self.runs: list[OperationRun] = []

    @override
    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert definition_id == self.description.contract.definition_id and deadline > 0
        return self.description

    @override
    def operation(self, request: Any, *, deadline: float) -> Any:
        if isinstance(request, OperationObserve):
            return super().operation(request, deadline=deadline)
        assert isinstance(request, OperationRun), request
        self.runs.append(request)
        return OperationRan(
            request_id=request.request_id,
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            receipt=OperationSubmissionReceiptV1(operation_id=observed_operation_id(), secret_requirement=None),
            started=True,
            observation=self._settled(),
        )

    def subscribe_operation_changes(self, changed: Callable[[], None]) -> Callable[[], None]:
        def ask() -> None:
            self.approval = _APPROVAL
            changed()

        timer = Timer(0.2, ask)
        timer.start()
        return timer.cancel

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        contract = self.description.contract
        projection = OperationPublicProjectionV1.model_validate(
            settled.projection.model_dump()
            | {
                "definition_id": contract.definition_id,
                "definition_contract": contract,
                "close_policy": contract.close_policy,
                "cancellation": contract.cancellation,
                "lifecycle": OperationLifecycle.RUNNING,
                "terminal_condition": None,
                "result_ref": None,
                "outside_approval": self.approval,
            }
        )
        return OperationObservationSuccessV1(projection=projection, event_page=settled.event_page)

    @override
    def read_profile_view(self, page_kinds: tuple[object, ...]) -> Any:
        return profile_view_storing_no_language(page_kinds)


async def _call(lease: _SigningInLease, tool: str, arguments: dict[str, object]) -> dict[str, Any]:
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool(tool, arguments)
    finally:
        await adapter.close()
    assert called.structured_content is not None and called.is_error is not True
    return called.structured_content


def _assert_told(reply: dict[str, Any]) -> None:
    projection = reply["reply"]["observation"]["projection"]
    assert projection["outside_approval"] == {
        "notice_code": "auth.clave-movil.approval-pending",
        "display_code": "YLL",
        "expires_at": _EXPIRES_AT.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    assert projection["pending_interaction"] == {"disposition": "none"}
    told = reply[TELL_PERSON_MEMBER]
    assert "YLL" in told and _EXPIRES_AT.astimezone().strftime("%H:%M:%S") in told
    assert reply["next_call"]["tool"] == "observe"


@pytest.mark.anyio
@pytest.mark.parametrize("compact", [True, False])
async def test_an_observation_says_what_to_tell_the_person(compact: bool) -> None:
    lease = _SigningInLease(uuid4(), approval=_APPROVAL)

    reply = await _call(
        lease,
        "observe",
        {
            "observation": {"operation_id": observed_operation_id(), "after_cursor": 0, "page_limit": 1},
            "compact": compact,
        },
    )

    _assert_told(reply)
    assert ("event_page" in reply["reply"]["observation"]) is not compact


@pytest.mark.anyio
async def test_a_waiting_execute_returns_as_soon_as_the_approval_is_asked_for() -> None:
    lease = _SigningInLease(uuid4())

    began = time.monotonic()
    reply = await _call(
        lease,
        "execute",
        {
            "definition_id": AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
            "payload": {},
            "wait_seconds": _WAIT_SECONDS,
        },
    )

    assert time.monotonic() - began < _WAIT_SECONDS
    assert "completion" not in reply
    _assert_told(reply)
    # The runtime's own wait ends only at settlement, so this operation is never waited for there.
    assert [run.settle_wait_ms for run in lease.runs] == [0]


@pytest.mark.anyio
async def test_an_operation_that_waits_for_nobody_tells_nothing() -> None:
    reply = await _call(
        _SigningInLease(uuid4()),
        "observe",
        {"observation": {"operation_id": observed_operation_id(), "after_cursor": 0, "page_limit": 1}},
    )

    assert reply["reply"]["observation"]["projection"]["outside_approval"] is None
    assert TELL_PERSON_MEMBER not in reply


@pytest.mark.parametrize("language", SUPPORTED_OUTPUT_LANGUAGES)
@pytest.mark.parametrize("notice_code", ["auth.clave-movil.approval-pending", "auth.clave-movil.qr-scan-pending"])
@pytest.mark.parametrize("display_code", ["YLL", None])
def test_the_words_carry_the_code_and_deadline_in_every_language(
    language: str, notice_code: str, display_code: str | None
) -> None:
    expires_at = _EXPIRES_AT + timedelta(minutes=1)
    approval = {"notice_code": notice_code, "display_code": display_code, "expires_at": expires_at.isoformat()}

    told = outside_approval_words(
        {"outcome": "reply", "reply": {"observation": {"projection": {"outside_approval": approval}}}}, language
    )

    assert told is not None and "%{" not in told
    assert expires_at.astimezone().strftime("%H:%M:%S") in told
    assert ("YLL" in told) is (display_code is not None)
