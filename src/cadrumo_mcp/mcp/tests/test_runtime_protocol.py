"""Protocol checks for a fresh, unauthenticated exact-profile adapter."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_vocabulary import AccessScope
from cadrumo_client.contracts.deadline_budget import DEFAULT_TIMEOUT_POLICY
from cadrumo_mcp.mcp.access_scope import surface_scope
from cadrumo_mcp.mcp.surfaces import DEFAULT_MCP_SURFACE, MCP_SURFACES

from .. import runtime_adapter as mcp_runtime
from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice
from ..server import build_server
from ..service_build import service_build
from .admitted_lease import admitted_access_status
from .notices import default_notice, profile_view_storing_no_language
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


@pytest.mark.anyio
async def test_fresh_adapter_orients_without_claiming_profile_access() -> None:
    profile_id = uuid4()
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=None)
    async with connected_server_and_client_session(build_server(adapter)) as client:
        advertised_tools = (await client.list_tools()).tools
        names = [tool.name for tool in advertised_tools]
        assert len(names) == len(set(names))
        assert {"status", "search", "execute", "result", "respond"} <= set(names)
        observe_schema = next(tool for tool in advertised_tools if tool.name == "observe").input_schema
        observation = observe_schema["properties"]["observation"]
        # An opaque object made agents guess connection fields instead of the
        # required replay cursor and page size when following an execute reply.
        assert set(observation["required"]) == {"operation_id", "after_cursor", "page_limit"}
        assert observation["additionalProperties"] is False
        cursor_ref = observation["properties"]["after_cursor"]["$ref"]
        limit_ref = observation["properties"]["page_limit"]["$ref"]
        cursor = observe_schema["$defs"][cursor_ref.removeprefix("#/$defs/")]
        limit = observe_schema["$defs"][limit_ref.removeprefix("#/$defs/")]
        assert cursor["minimum"] == 0
        assert limit["exclusiveMinimum"] == 0
        assert limit["maximum"] > 0
        # No tool signs in, names a key, requests one, or acts outside the profile.
        assert not {
            "authorization_prepare",
            "authorization_request",
            "authorization_poll",
            "authenticate",
            "session",
            "installation",
        } & set(names)

        status = await client.call_tool("status", {"detail": "full"})
        assert status.is_error is False
        assert status.structured_content == {
            "outcome": "status",
            "profile_id": str(profile_id),
            "authenticated": False,
            "session": "none",
            "surface": "full",
            "build": service_build(),
            "denial": "authentication_required",
            "remedy": default_notice(McpNotice.SIGN_IN_REMEDY),
        }

        private = await client.call_tool("observe", {"observation": {}})
        assert private.is_error is True
        assert private.structured_content == {
            "outcome": "refused",
            "code": "authentication_required",
            "remedy": default_notice(McpNotice.SIGN_IN_REMEDY),
        }

        invalid = await client.call_tool("control", {"action": "erase", "operation_id": "unsafe"})
        assert invalid.is_error is True
        control_schema = next(tool for tool in advertised_tools if tool.name == "control").input_schema
        actions = control_schema["properties"]["action"]["enum"]
        assert "erase" not in actions
        # The refusal names the field and the choices the tool advertises, and repeats no value it was given.
        assert invalid.structured_content == {
            "outcome": "refused",
            "code": "invalid_request",
            "faults": [
                {
                    "location": ["action"],
                    "type": "not_a_choice",
                    "message": default_notice(McpNotice.FIELD_NOT_A_CHOICE, field="action", choices=", ".join(actions)),
                    "choices": actions,
                }
            ],
        }
    await adapter.close()


class _RuntimeClientStub:
    """One exact frontend connection with observable close ownership."""

    def __init__(self, profile_id: UUID) -> None:
        self.profile_id = profile_id
        self.frontend = OperationFrontendProjection.EXTERNAL_CLIENT
        self.session_id = uuid4()
        self.session_expires_at = now() + timedelta(minutes=5)
        self.close_count = 0

    def status(self) -> SimpleNamespace:
        return SimpleNamespace(
            status=admitted_access_status(
                self.profile_id, self.session_id, expires_at=self.session_expires_at, operations=frozenset()
            )
        )

    def subscribe_session_retirement(self, receive: object) -> None:
        """The runtime retires no lease of this double."""

    def subscribe_lifecycle_notices(self, receive: object) -> None:
        """The runtime sends this double no lifecycle notice."""

    def read_profile_view(self, page_kinds: tuple[object, ...]) -> SimpleNamespace:
        return profile_view_storing_no_language(page_kinds)

    def close(self) -> None:
        self.close_count += 1


@pytest.mark.anyio
async def test_the_configured_key_admits_exact_profile_for_mcp_and_close_releases_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_id = uuid4()
    credential_reference = uuid4()
    admitted = _RuntimeClientStub(profile_id)
    opened: list[tuple[UUID, UUID, OperationFrontendProjection]] = []

    async def open_credential_client(
        *,
        profile_id: UUID,
        credential_reference: UUID,
        frontend: OperationFrontendProjection,
        timeout: float,
        scope: AccessScope,
    ) -> _RuntimeClientStub:
        assert timeout == DEFAULT_TIMEOUT_POLICY.timeout_seconds
        assert scope == surface_scope(MCP_SURFACES[DEFAULT_MCP_SURFACE])
        opened.append((profile_id, credential_reference, frontend))
        return admitted

    monkeypatch.setattr(mcp_runtime, "open_installed_credential_client", open_credential_client)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=None)
    try:
        await adapter.bootstrap_reference(credential_reference)
        async with connected_server_and_client_session(build_server(adapter)) as client:
            status = await client.call_tool("status", {"detail": "full"})
            assert status.is_error is False
            assert status.structured_content == {
                "outcome": "status",
                "session": "key",
                "authenticated": True,
                "grant_required": True,
                "surface": "full",
                "build": service_build(),
                "status": admitted.status().status.model_dump(mode="json"),
            }
            assert adapter.client is admitted

        assert opened == [(profile_id, credential_reference, OperationFrontendProjection.EXTERNAL_CLIENT)]
    finally:
        await adapter.close()
    assert admitted.close_count == 1
