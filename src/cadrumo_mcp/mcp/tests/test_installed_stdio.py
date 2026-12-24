"""The installed stdio executable answers its tool list and status, and nothing else, before anyone is admitted.

No runtime serves the storage root these tests give the server, and nobody is
signed in. An agent works only inside the profile the person signed in to, so
reference data, discovery and the profile's operations are all refused, each
with the remedy that tells the agent to ask the person to sign in to Cadrumo.
"""

from __future__ import annotations

import json
import os
import sys
import sysconfig
from pathlib import Path
from uuid import UUID, uuid4

import anyio
import pytest
from anyio.streams.buffered import BufferedByteReceiveStream
from mcp import ClientSession, MCPError
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import (
    INVALID_REQUEST,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    ClientCapabilities,
    Implementation,
    InitializeRequestParams,
    JSONRPCRequest,
)

from cadrumo.application.auth.auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.product_identity import PRODUCT_IDENTITY
from cadrumo.domain.calculations.registry.authority_location import bundled_authority_descriptor_path

from ..service_build import service_build
from ..surfaces import MCP_SURFACES, McpSurfaceName

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_PROFILE_CALL: tuple[str, dict[str, object]] = ("observe", {"observation": {}})
"""A tool that reads the profile's own operations, so it is answered only under a session."""


def _installed_server(tmp_path: Path, profile_id: UUID, *arguments: str) -> StdioServerParameters:
    executable = Path(sysconfig.get_path("scripts")) / ("cadrumo-mcp.exe" if sys.platform == "win32" else "cadrumo-mcp")
    assert executable.is_file(), "the installed MCP entry point is required"
    return StdioServerParameters(
        command=str(executable),
        args=["--profile-id", str(profile_id), *arguments],
        cwd=tmp_path,
        env={
            "CADRUMO_STORAGE_ROOT": str(tmp_path / "storage"),
            "CADRUMO_AUTHORITY_ROOT": str(bundled_authority_descriptor_path().parent),
            "PYDANTIC_DISABLE_PLUGINS": "__all__",
        },
    )


_UNADMITTED: tuple[tuple[str, dict[str, object]], ...] = (
    _PROFILE_CALL,
    ("authority", {"query": "auth_providers"}),
    ("corpus_search", {"query": "iva"}),
    ("views", {"query": "ledger"}),
    ("search", {"query": AUTH_READ_OPERATION_DEFINITION_ID, "limit": 3}),
    ("describe", {"definition_id": AUTH_READ_OPERATION_DEFINITION_ID}),
)
"""Every kind of call but status: none of them answers without a session."""

_REMOVED_TOOLS = frozenset(
    {
        "session",
        "installation",
        "authenticate",
        "authorization_prepare",
        "authorization_request",
        "authorization_poll",
        # The retired floor tool that served the operating rules and skills.
        "harness_load",
    }
)


_RUNTIME_REMEDIES = frozenset(
    tr("common.runtime.manager_unavailable_remedy", locale=language, product=PRODUCT_IDENTITY.prose_name)
    for language in OutputLanguage
)
"""The remedy for a runtime that is not running, in whichever language the server speaks."""


def _assert_runtime_unavailable(content: object, **expected: object) -> None:
    """No runtime serves this test, so the server says so, with the remedy that names the manager.

    The runtime answers which profile is selected, so a server with none to
    ask never tells the agent to have the person sign in.
    """
    assert isinstance(content, dict)
    assert content.get("remedy") in _RUNTIME_REMEDIES, content
    assert {key: value for key, value in content.items() if key != "remedy"} == expected, content


def _status_without_a_runtime(profile_id: UUID) -> dict[str, object]:
    return {
        "outcome": "status",
        "profile_id": str(profile_id),
        "authenticated": False,
        "session": "none",
        "surface": "full",
        "build": service_build(),
        "denial": "runtime_unavailable",
    }


@pytest.mark.anyio
async def test_installed_stdio_serves_a_client_that_never_sends_the_handshake(tmp_path: Path) -> None:
    profile_id = uuid4()
    # The child's stderr goes to a real file: a captured stream has no descriptor to hand to a process.
    with (tmp_path / "server.stderr").open("w", encoding="utf-8") as error_log:
        transport = stdio_client(_installed_server(tmp_path, profile_id), errlog=error_log)
        async with Client(transport, read_timeout_seconds=45, cache=None) as client:
            # The client asked what the server speaks and adopted it; no initialize was sent.
            assert client.session.initialize_result is None
            assert client.session.protocol_version == LATEST_PROTOCOL_VERSION
            tools = (await client.list_tools()).tools
            status = await client.call_tool("status", {"detail": "full"})
            refused = [await client.call_tool(name, arguments) for name, arguments in _UNADMITTED]
            # The server serves no document of its own, so a resource read reaches no handler at all.
            with pytest.raises(MCPError) as unread:
                await client.read_resource("cadrumo://any/document")

    assert unread.value.code == METHOD_NOT_FOUND
    names = {tool.name for tool in tools}
    assert {"status", "execute", "authority", "search"} <= names
    assert not names & _REMOVED_TOOLS
    assert all(tool.annotations is not None for tool in tools)
    assert status.is_error is False
    _assert_runtime_unavailable(status.structured_content, **_status_without_a_runtime(profile_id))
    for (name, _arguments), answer in zip(_UNADMITTED, refused, strict=True):
        assert answer.is_error is True, name
        _assert_runtime_unavailable(answer.structured_content, outcome="refused", code="runtime_unavailable")


@pytest.mark.anyio
async def test_installed_stdio_answers_a_handshaking_client_the_same_way(tmp_path: Path) -> None:
    profile_id = uuid4()
    with (tmp_path / "server.stderr").open("w", encoding="utf-8") as error_log:
        async with (
            stdio_client(_installed_server(tmp_path, profile_id), errlog=error_log) as (reader, writer),
            ClientSession(reader, writer, read_timeout_seconds=45) as client,
        ):
            handshake = await client.initialize()
            status = await client.call_tool("status", {"detail": "full"})
            authority = await client.call_tool(
                "authority", {"query": "describe", "modelo": "100", "filing_year": 2024, "period": "0A"}
            )
            removed = [await client.call_tool(name, {}) for name in sorted(_REMOVED_TOOLS)]

    assert handshake.capabilities.resources is None
    assert status.is_error is False
    _assert_runtime_unavailable(status.structured_content, **_status_without_a_runtime(profile_id))
    assert authority.is_error is True
    _assert_runtime_unavailable(authority.structured_content, outcome="refused", code="runtime_unavailable")
    for answer in removed:
        assert answer.is_error is True
        assert answer.structured_content == {"outcome": "refused", "code": "unknown_tool"}


@pytest.mark.anyio
async def test_installed_stdio_on_a_narrowed_surface_lists_its_tools_and_answers_nothing_else_without_a_session(
    tmp_path: Path,
) -> None:
    surface = MCP_SURFACES[McpSurfaceName.READ_ONLY_LOCAL]
    with (tmp_path / "server.stderr").open("w", encoding="utf-8") as error_log:
        transport = stdio_client(
            _installed_server(tmp_path, uuid4(), "--surface", surface.name.value), errlog=error_log
        )
        async with Client(transport, read_timeout_seconds=45, cache=None) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            found = await client.call_tool("search", {"limit": 100})

    assert names == surface.tools
    assert found.is_error is True
    _assert_runtime_unavailable(found.structured_content, outcome="refused", code="runtime_unavailable")


_UNPARSEABLE_LINES = (
    b'{"jsonrpc": "2.0", "id": 7, "method": "ping"',
    # Well-formed text, but a lone surrogate escape names no character, so the JSON parser refuses it.
    rb'{"jsonrpc": "2.0", "id": 8, "method": "ping", "params": {"note": "\ud800"}}',
)

_NON_MESSAGE_LINES = (
    # MCP takes no batches, so even an empty batch is one invalid request.
    b"[]",
    b'{"a": 1}',
    # A readable id names the request being refused.
    b'{"jsonrpc": "2.0", "id": 9}',
)


async def _answers_before_and_to_initialize(tmp_path: Path, lines: tuple[bytes, ...]) -> list[dict[str, object]]:
    """Write ``lines`` and then an initialize request to the installed server, returning one answer per line."""
    parameters = _installed_server(tmp_path, uuid4())
    initialize = JSONRPCRequest(
        jsonrpc="2.0",
        id=1,
        method="initialize",
        params=InitializeRequestParams(
            protocol_version=LATEST_PROTOCOL_VERSION,
            capabilities=ClientCapabilities(),
            client_info=Implementation(name="malformed-line-probe", version="1"),
        ).model_dump(mode="json", by_alias=True, exclude_none=True),
    )
    with (tmp_path / "server.stderr").open("w", encoding="utf-8") as error_log:
        async with await anyio.open_process(
            [parameters.command, *parameters.args],
            cwd=parameters.cwd,
            env={**os.environ, **(parameters.env or {})},
            stderr=error_log,
        ) as process:
            assert process.stdin is not None and process.stdout is not None
            for line in lines:
                await process.stdin.send(line + b"\n")
            await process.stdin.send(initialize.model_dump_json(by_alias=True, exclude_none=True).encode() + b"\n")
            replies = BufferedByteReceiveStream(process.stdout)
            answers: list[dict[str, object]] = []
            with anyio.fail_after(45):
                for _ in range(len(lines) + 1):
                    answer = json.loads(await replies.receive_until(b"\n", 1 << 20))
                    assert isinstance(answer, dict)
                    answers.append(answer)
            await process.stdin.aclose()
            with anyio.fail_after(45):
                await process.wait()
    return answers


def _assert_initialized(answer: dict[str, object]) -> None:
    assert answer["id"] == 1
    assert "error" not in answer
    result = answer["result"]
    assert isinstance(result, dict)
    assert result["serverInfo"]["name"] == "cadrumo"


@pytest.mark.anyio
async def test_installed_stdio_answers_an_unparseable_line_with_a_parse_error_and_keeps_serving(
    tmp_path: Path,
) -> None:
    answers = await _answers_before_and_to_initialize(tmp_path, _UNPARSEABLE_LINES)

    refusal = {"jsonrpc": "2.0", "id": None, "error": {"code": PARSE_ERROR, "message": "Parse error"}}
    assert answers[:2] == [refusal, refusal]
    _assert_initialized(answers[2])


@pytest.mark.anyio
async def test_installed_stdio_answers_json_that_is_no_message_with_an_invalid_request_and_keeps_serving(
    tmp_path: Path,
) -> None:
    answers = await _answers_before_and_to_initialize(tmp_path, _NON_MESSAGE_LINES)

    def refusal(request_id: int | None) -> dict[str, object]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": INVALID_REQUEST, "message": "Invalid Request"}}

    assert answers[:3] == [refusal(None), refusal(None), refusal(9)]
    _assert_initialized(answers[3])
