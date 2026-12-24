"""A reply is served compact unless the call asks for all of it, and a compact one hides no outcome.

The server, its adapter and the serializer are the real ones; the lease
stands in for the runtime's connection.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast, override
from uuid import uuid4

import pytest

from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.transport.frontend_client import FrontendClient

from ..runtime_adapter import RuntimeMcpAdapter
from ..runtime_admission import McpAdmission
from ..server import build_server
from ..service_build import service_build
from .admitted_lease import AdmittedLease, admitted_access_status
from .session import connected_server_and_client_session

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
