"""Lost MCP submit replies cannot be presented as known prewrite refusals."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Literal, NoReturn, cast
from uuid import UUID, uuid4

import pytest
from mcp.types import TextContent

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.application.auth.read_operation import build_auth_read_definition, build_auth_read_registration
from cadrumo.application.operations.registry import OperationPublicDefinitionDescriptionV1, OperationRegistry
from cadrumo.core.operations import OperationFrontendProjection, profile_operation_subject
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.operation_access import OperationSubmit, OperationSubmitted
from cadrumo_client.contracts.profile_access import AccessRefusal
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ..runtime_adapter import RuntimeMcpAdapter
from ..server import build_server
from .notices import profile_view_storing_no_language
from .session import connected_server_and_client_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


def _unused_ports(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("a contract description must not construct executor ports")


def _registry() -> OperationRegistry:
    """Compose the real public contract of the one operation these submissions name."""
    definition = build_auth_read_definition(_unused_ports)
    return OperationRegistry(
        definitions=(definition,), public_registrations=(build_auth_read_registration(definition),)
    )


class _SubmitClient:
    def __init__(
        self,
        profile_id: UUID,
        *,
        fail_description: bool = False,
        submit_failure: Literal["runtime", "timeout", "os", "access", "wire_runtime", "wire_access"] = "runtime",
    ) -> None:
        self.profile_id = profile_id
        self.frontend = OperationFrontendProjection.EXTERNAL_CLIENT
        self.session_id = uuid4()
        self.fail_description = fail_description
        self.submit_failure = submit_failure
        self.submissions: list[OperationSubmit] = []
        self.closed = False
        self._registry = _registry()

    def describe(self, definition_id: str, *, deadline: float) -> OperationPublicDefinitionDescriptionV1:
        assert deadline > 0
        if self.fail_description:
            raise FrontendRefusedError("operation_denied")
        return self._registry.describe_public_definition(definition_id)

    def operation(self, request: OperationSubmit, *, deadline: float) -> object:
        assert deadline > 0
        self.submissions.append(request)
        if self.submit_failure == "timeout":
            raise TimeoutError("synthetic transport timeout")
        if self.submit_failure == "os":
            raise OSError("synthetic transport close failure")
        if self.submit_failure == "access":
            raise FrontendRefusedError("operation_denied")
        if self.submit_failure in {"wire_runtime", "wire_access"}:
            FrontendClient._reply(
                AccessRefusal(
                    request_id=request.request_id,
                    runtime_boot_id=uuid4(),
                    connection_id=uuid4(),
                    code=RefusalCode.TIMEOUT
                    if self.submit_failure == "wire_runtime"
                    else AccessDenialCode.PERIOD_DENIED,
                ),
                OperationSubmitted,
            )
        raise RefusalError(RefusalCode.TIMEOUT)

    def read_profile_view(self, page_kinds: tuple[object, ...]) -> SimpleNamespace:
        return profile_view_storing_no_language(page_kinds)

    def close(self) -> None:
        self.closed = True


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure", "code"),
    (
        ("runtime", RefusalCode.TIMEOUT.value),
        ("wire_runtime", RefusalCode.TIMEOUT.value),
        ("timeout", RefusalCode.TIMEOUT.value),
        ("os", RefusalCode.CONNECTION_CLOSED.value),
    ),
)
async def test_lost_submit_reply_is_unresolved_with_only_safe_request_correlation(
    failure: Literal["runtime", "wire_runtime", "timeout", "os"], code: str
) -> None:
    profile_id = uuid4()
    client = _SubmitClient(profile_id, submit_failure=failure)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            submitted = await sdk.call_tool(
                "execute",
                {
                    "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
                    "subject_ref": profile_operation_subject(str(profile_id)),
                    "payload": {"kind": "status"},
                },
            )
            # An effect that is not known is no error: an errored call invites the repeat that could run it twice.
            assert submitted.is_error is False
            result = submitted.structured_content
            assert result is not None
            assert result["outcome"] == "unresolved"
            assert result["code"] == code
            assert result["definition_id"] == AUTH_READ_OPERATION_DEFINITION_ID
            assert "operation_id" not in result and "receipt" not in result
            assert len(client.submissions) == 1
            assert UUID(str(result["request_id"])) == client.submissions[0].request_id
            told = result["unknown_outcome"]
            assert "not known" in told and "Do not repeat this call" in told
            assert "request_id" in told and "definition_id" in told and "idempotency_key" in told
            # The text block carries the same document for a client that reads no structured content.
            (block,) = submitted.content
            assert isinstance(block, TextContent) and json.loads(block.text) == result
    finally:
        await adapter.close()
    assert client.closed


@pytest.mark.anyio
async def test_known_pre_submit_description_denial_stays_refused_without_dispatch() -> None:
    profile_id = uuid4()
    client = _SubmitClient(profile_id, fail_description=True)
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            refused = await sdk.call_tool(
                "execute",
                {
                    "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
                    "subject_ref": profile_operation_subject(str(profile_id)),
                    "payload": {"kind": "status"},
                },
            )
        # A refusal is known, so it stays an error and says nothing about an unknown outcome.
        assert refused.is_error is True
        assert refused.structured_content == {"outcome": "refused", "code": "operation_denied"}
        assert client.submissions == []
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_authoritative_access_refusal_after_submit_dispatch_remains_refused() -> None:
    profile_id = uuid4()
    client = _SubmitClient(profile_id, submit_failure="access")
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call(
            "execute",
            {
                "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
                "subject_ref": profile_operation_subject(str(profile_id)),
                "payload": {"kind": "status"},
            },
        )
        assert result == {"outcome": "refused", "code": "operation_denied"}
        assert len(client.submissions) == 1
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_received_period_denial_after_submit_dispatch_is_authoritative_refusal() -> None:
    profile_id = uuid4()
    client = _SubmitClient(profile_id, submit_failure="wire_access")
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    try:
        result = await adapter.call(
            "execute",
            {
                "definition_id": AUTH_READ_OPERATION_DEFINITION_ID,
                "subject_ref": profile_operation_subject(str(profile_id)),
                "payload": {"kind": "status"},
            },
        )
        assert result == {"outcome": "refused", "code": AccessDenialCode.PERIOD_DENIED.value}
        assert len(client.submissions) == 1
        assert "receipt" not in result and "operation_id" not in result
    finally:
        await adapter.close()
