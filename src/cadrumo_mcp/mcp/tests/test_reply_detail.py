"""A reply is served compact unless the call asks for all of it, and a compact one hides no outcome.

The server, its adapter and the serializer are the real ones; the lease
stands in for the runtime's connection.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast, override
from uuid import uuid4

import pytest

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationSuccessV1,
    OperationSubmissionReceiptV1,
)
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.operation_access import OperationObserve, OperationRan, OperationRun
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..protocol_contract import UNKNOWN_OUTCOME_MEMBER
from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..server import build_server
from ..service_build import service_build
from .admitted_lease import AdmittedLease, admitted_access_status
from .notices import profile_view_storing_no_language
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_COMPACT_BYTES = 500
_OPERATIONS = frozenset(f"synthetic.operation-{number}" for number in range(300))


class _ScopedLease(AdmittedLease):
    """A lease whose session admits as many operations as an attended one does."""

    def __init__(self) -> None:
        super().__init__(uuid4())
        self._status = admitted_access_status(
            self.profile_id, self.session_id, expires_at=now() + timedelta(minutes=5), operations=_OPERATIONS
        )


class _DeniedLease(_ScopedLease):
    """A lease the runtime reports denied while its connection is still held."""

    @override
    def status(self) -> SimpleNamespace:
        status = super().status().status
        return SimpleNamespace(status=status.model_copy(update={"denial": AccessDenialCode.PROFILE_LOCKED}))


async def _status(adapter: RuntimeMcpAdapter, **arguments: object) -> tuple[dict[str, Any], str]:
    async with connected_server_and_client_session(build_server(adapter)) as sdk:
        called = await sdk.call_tool("status", arguments)
    assert called.is_error is False and called.structured_content is not None
    [block] = called.content
    text = cast(Any, block).text
    assert json.loads(text) == called.structured_content
    return called.structured_content, text


def _adapter(lease: AdmittedLease, *, door: bool = False) -> RuntimeMcpAdapter:
    return RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease), door=door)


@pytest.mark.anyio
async def test_status_says_who_is_signed_in_until_when_and_lists_no_operation() -> None:
    lease = _ScopedLease()
    held = lease.status().status.model_dump(mode="json")
    adapter = _adapter(lease)
    try:
        compact, text = await _status(adapter)
        named, _ = await _status(adapter, detail="compact")
        full, _ = await _status(adapter, detail="full")
    finally:
        await adapter.close()

    assert compact == {
        "outcome": "status",
        "authenticated": True,
        "surface": "full",
        "profile_id": str(lease.profile_id),
        "session_expires_at": held["session_expires_at"],
    }
    assert named == compact
    assert len(text.encode()) <= _COMPACT_BYTES
    assert full["status"] == held and set(full["status"]["effective_scope"]["operations"]) == _OPERATIONS
    assert (full["session"], full["build"]) == (McpAdmission.KEY.value, service_build())


@pytest.mark.anyio
async def test_a_denied_session_is_as_visible_in_the_compact_status() -> None:
    adapter = _adapter(_DeniedLease())
    try:
        compact, _ = await _status(adapter)
        full, _ = await _status(adapter, detail="full")
    finally:
        await adapter.close()

    assert full["status"]["denial"] == AccessDenialCode.PROFILE_LOCKED.value
    assert compact["authenticated"] is False
    assert compact["denial"] == AccessDenialCode.PROFILE_LOCKED.value
    assert compact.get("remedy") == full.get("remedy")


@pytest.mark.anyio
async def test_the_compact_status_of_a_door_names_its_profile() -> None:
    lease = _ScopedLease()
    adapter = _adapter(lease, door=True)
    try:
        compact, _ = await _status(adapter)
    finally:
        await adapter.close()

    assert compact == {
        "outcome": "status",
        "authenticated": True,
        "surface": "full",
        "profile_id": str(lease.profile_id),
    }


@pytest.mark.anyio
async def test_the_compact_status_without_a_session_keeps_the_denial_and_the_remedy() -> None:
    adapter = RuntimeMcpAdapter(profile_id=uuid4(), client=None)
    try:
        compact, _ = await _status(adapter)
        full, _ = await _status(adapter, detail="full")
    finally:
        await adapter.close()

    assert full["session"] == "none"
    assert compact == {key: item for key, item in full.items() if key not in {"session", "build"}}
    assert compact["authenticated"] is False and compact["denial"]


@pytest.mark.anyio
async def test_a_detail_that_is_not_served_is_refused_with_the_ones_that_are() -> None:
    adapter = _adapter(_ScopedLease())
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool("status", {"detail": "brief"})
    finally:
        await adapter.close()

    assert called.is_error is True and called.structured_content is not None
    [fault] = called.structured_content["faults"]
    assert (fault["location"], fault["choices"]) == (["detail"], ["compact", "full"])


_REFUSAL_CODE = "REFUSED_MODELO_LOCAL_OBSERVATION"


class _RunLease(ObservedClient):
    """A lease that starts what it is given and observes it with ``observed`` laid over a settled success."""

    def __init__(self, observed: Mapping[str, object] | None = None, *, result_is_lost: bool = False) -> None:
        super().__init__(uuid4(), auth_registry())
        self.observed = observed or {}
        self.result_is_lost = result_is_lost

    @override
    def operation(self, request: Any, *, deadline: float) -> Any:
        if isinstance(request, OperationObserve):
            return super().operation(request, deadline=deadline)
        assert isinstance(request, OperationRun), request
        return OperationRan(
            request_id=request.request_id,
            runtime_boot_id=uuid4(),
            connection_id=uuid4(),
            receipt=OperationSubmissionReceiptV1(operation_id=observed_operation_id(), secret_requirement=None),
            started=True,
            observation=self._settled(),
        )

    @override
    def read_result_document(self, result: Any, *, deadline: float) -> Any:
        if self.result_is_lost:
            raise ConnectionResetError
        return super().read_result_document(result, deadline=deadline)

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        projection = OperationPublicProjectionV1.model_validate(settled.projection.model_dump() | dict(self.observed))
        return OperationObservationSuccessV1(projection=projection, event_page=settled.event_page)

    @override
    def read_profile_view(self, page_kinds: tuple[object, ...]) -> Any:
        return profile_view_storing_no_language(page_kinds)


async def _execute(lease: _RunLease, **arguments: object) -> tuple[bool, dict[str, Any]]:
    adapter = RuntimeMcpAdapter(profile_id=lease.profile_id, client=cast(FrontendClient, lease))
    call = {"definition_id": AUTH_READ_OPERATION_DEFINITION_ID, "payload": {"kind": "status"}, "wait_seconds": 1}
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            called = await sdk.call_tool("execute", call | arguments)
    finally:
        await adapter.close()
    assert called.structured_content is not None
    return called.is_error is True, called.structured_content


@pytest.mark.anyio
async def test_a_completed_execute_answers_its_completion_and_effect_once() -> None:
    is_error, compact = await _execute(_RunLease({"effect": OperationEffect.UPDATED}))
    _, full = await _execute(_RunLease({"effect": OperationEffect.UPDATED}), detail="full")

    assert is_error is False
    assert compact["receipt"] == {"operation_id": observed_operation_id()}
    assert compact["effect"] == "updated"
    assert not {"start", "reply"} & set(compact)
    assert compact["completion"]["operation_outcome"] == "succeeded"
    document, whole = compact["completion"]["document"], full["completion"]["document"]
    assert (document["outcome"], document["projection"]) == (whole["outcome"], whole["projection"])
    assert compact["page"] == full["page"]
    assert full["start"]["kind"] == "operation_acknowledged"
    assert full["reply"]["observation"]["projection"]["effect"] == "updated"
    assert "effect" not in full


@pytest.mark.anyio
async def test_a_refused_execute_is_the_same_refusal_in_either_detail() -> None:
    refused: dict[str, object] = {
        "terminal_condition": OperationTerminalCondition.REFUSED,
        "result_ref": None,
        "refusal_ref": _REFUSAL_CODE,
    }
    compact_error, compact = await _execute(_RunLease(refused))
    full_error, full = await _execute(_RunLease(refused), detail="full")

    assert compact_error is full_error is True
    assert (compact["completion"]["operation_outcome"], compact["completion"]["refusal_code"]) == (
        "refused",
        _REFUSAL_CODE,
    )
    assert compact["effect"] == "none"
    assert {key: item for key, item in full["completion"].items() if key != "document"} == {
        key: item for key, item in compact["completion"].items() if key != "document"
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("observed", "result_is_lost"),
    [
        pytest.param({"effect": OperationEffect.UNKNOWN}, False, id="effect-unknown"),
        pytest.param(
            {"lifecycle": OperationLifecycle.SETTLING, "terminal_condition": None, "result_ref": None},
            False,
            id="settling",
        ),
        pytest.param(
            {"lifecycle": OperationLifecycle.RUNNING, "terminal_condition": None, "result_ref": None},
            False,
            id="running",
        ),
        pytest.param({}, True, id="result-read-lost"),
    ],
)
async def test_an_execute_whose_outcome_is_not_settled_is_served_whole(
    observed: dict[str, object], result_is_lost: bool
) -> None:
    held = _RunLease(observed, result_is_lost=result_is_lost)
    compact_error, compact = await _execute(held)
    full_error, full = await _execute(held, detail="full")

    assert compact_error is full_error is False
    assert set(compact) == set(full)
    shown = compact["reply"]["observation"]["projection"]
    assert shown == full["reply"]["observation"]["projection"]
    assert compact.get("next_call") == full.get("next_call")
    if shown["lifecycle"] != "running":
        assert compact[UNKNOWN_OUTCOME_MEMBER] == full[UNKNOWN_OUTCOME_MEMBER]


@pytest.mark.anyio
async def test_an_execute_the_runtime_refuses_keeps_its_code() -> None:
    class _RefusingLease(_RunLease):
        @override
        def operation(self, request: Any, *, deadline: float) -> Any:
            raise FrontendRefusedError(AccessDenialCode.OPERATION_DENIED.value)

    is_error, refused = await _execute(_RefusingLease())

    assert is_error is True
    assert (refused["outcome"], refused["code"]) == ("refused", AccessDenialCode.OPERATION_DENIED.value)
