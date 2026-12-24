"""MCP SDK transport wiring for the client-owned runtime adapter."""

from __future__ import annotations

import contextvars
import json
from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol, Self, cast
from uuid import UUID

import anyio

from cadrumo.domain.calculations.registry.authority import release_bundled_indexed_authority

from .operation_guidance import operation_guidance
from .progress_relay import ProgressSink, RelayedProgress, relayed_progress
from .protocol_contract import (
    MCP_TOOL_HINTS,
    TELL_PERSON_MEMBER,
    UNKNOWN_OUTCOME_MEMBER,
    has_refusal,
    mcp_tool_catalogue,
    outside_approval_words,
    tool_title,
    unknown_outcome_notice,
)
from .reply_detail import reply_in_detail
from .served_words import notice
from .surfaces import DEFAULT_MCP_SURFACE, MCP_SURFACES, McpSurface

if TYPE_CHECKING:
    from mcp.server import Server
    from mcp.server.context import ServerRequestContext
    from mcp.shared.message import SessionMessage
    from mcp.types import JSONRPCError, RequestId
    from pydantic_core import ErrorDetails

    from .runtime_adapter import RuntimeMcpAdapter


def build_server(adapter: RuntimeMcpAdapter) -> Server:
    """Register the tools of the adapter's surface around one adapter."""
    from mcp.server import Server
    from mcp.types import (
        CallToolRequestParams,
        CallToolResult,
        ListToolsResult,
        TextContent,
        Tool,
        ToolAnnotations,
    )

    def annotations(name: str, language: str) -> ToolAnnotations:
        hints = MCP_TOOL_HINTS[name]
        return ToolAnnotations(
            title=tool_title(name, language),
            read_only_hint=hints.read_only,
            destructive_hint=hints.destructive,
            idempotent_hint=hints.idempotent,
            open_world_hint=hints.open_world,
        )

    async def list_tools(_context: object, _params: object) -> ListToolsResult:
        # Before a session is held this reads nothing of the runtime: the settings default words the list.
        language = await adapter.language()
        return ListToolsResult(
            tools=[
                Tool(
                    name=name,
                    description=description,
                    input_schema=cast(dict[str, Any], schema),
                    annotations=annotations(name, language),
                )
                for name, description, schema in mcp_tool_catalogue(language)
                if name in adapter.surface.tools
            ]
        )

    async def call_tool(context: ServerRequestContext[Any], params: CallToolRequestParams) -> CallToolResult:
        result = await adapter.call(params.name, params.arguments or {})
        await _relay_progress(context, params.name, result)
        unknown = unknown_outcome_notice(result)
        if unknown is not None:
            which, values = unknown
            result = {**result, UNKNOWN_OUTCOME_MEMBER: notice(which, await adapter.language(), **values)}
        told = outside_approval_words(result, await adapter.language())
        if told is not None:
            result = {**result, TELL_PERSON_MEMBER: told}
        arguments = params.arguments or {}
        result = operation_guidance(params.name, result, compact=arguments.get("compact") is True)
        result = reply_in_detail(params.name, result, arguments)
        # The text block repeats the document for a client that reads no structured content.
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False, separators=(",", ":")))],
            structured_content=result,
            is_error=has_refusal(result),
        )

    # The server serves no resource: everything it answers is a tool call.
    return Server("cadrumo", on_list_tools=list_tools, on_call_tool=call_tool)


def _progress_sink(context: ServerRequestContext[Any]) -> ProgressSink | None:
    """Return what sends one progress figure to the client, or ``None`` when it supplied no progress token."""
    meta = context.meta
    token = None if meta is None else meta.get("progress_token")
    if token is None:
        return None

    async def send(figure: RelayedProgress) -> None:
        await context.session.send_progress_notification(
            token,
            figure.progress,
            figure.total,
            related_request_id=None if context.request_id is None else str(context.request_id),
        )

    return send


async def _relay_progress(context: ServerRequestContext[Any], tool: str, result: dict[str, Any]) -> None:
    """Send each progress figure an observation carried, when the client supplied a progress token."""
    send = _progress_sink(context)
    if send is None:
        return
    for figure in relayed_progress(tool, result):
        await send(figure)


def serve(
    *,
    profile_id: UUID | None = None,
    credential_reference: UUID | None = None,
    surface: McpSurface = MCP_SURFACES[DEFAULT_MCP_SURFACE],
) -> None:
    """Run one stdio adapter on one surface; EOF closes its lease, never the shared runtime.

    With a credential reference, which only the person's launch configuration
    gives, the adapter authenticates by that enrolled key for the named
    profile. Without one it starts with no session and requests scoped
    attendance from the person holding the selected profile. No human receipt
    is read or presented by this external connection.
    """
    from mcp.server.lowlevel import NotificationOptions
    from mcp.server.stdio import stdio_server

    async def run() -> None:
        from .runtime_adapter import RuntimeMcpAdapter

        adapter = RuntimeMcpAdapter(
            profile_id=profile_id, client=None, surface=surface, requests_attendance=credential_reference is None
        )
        try:
            if credential_reference is not None:
                await adapter.bootstrap_reference(credential_reference)
            server = build_server(adapter)
            async with stdio_server() as (read_stream, write_stream):
                await server.run(
                    MalformedLineAnsweringStream(read_stream, write_stream),
                    write_stream,
                    server.create_initialization_options(NotificationOptions(), experimental_capabilities={}),
                )
        finally:
            await adapter.close()

    serve_until_orderly_shutdown(lambda: anyio.run(run))


_PARSE_ERROR_MESSAGE = "Parse error"
"""The JSON-RPC 2.0 wording for code -32700, as the SDK's HTTP door answers an unparseable body."""

_INVALID_REQUEST_MESSAGE = "Invalid Request"
"""The JSON-RPC 2.0 wording for code -32600, JSON that is not a message; the SDK names only the code."""


class _InboundItems(Protocol):
    """What the stdio reader yields: a message, or the exception a line raised."""

    last_context: contextvars.Context | None

    async def receive(self) -> SessionMessage | Exception: ...
    async def aclose(self) -> None: ...


class _OutboundMessages(Protocol):
    async def send(self, item: SessionMessage, /) -> None: ...


class MalformedLineAnsweringStream:
    """Relay a stdio read stream, answering each line that is not a JSON-RPC message with a JSON-RPC error.

    The stdio reader puts the exception a line raised into the read stream,
    and the server loop drops it unanswered, so a client would wait out its
    timeout. JSON-RPC 2.0 answers text that is not JSON with code -32700 and a
    null id, since no id can be read from it, and JSON that is not a message
    with code -32600, naming the request's id only where one can be read.
    MCP takes no batches, so any array, even an empty one, is one invalid request.
    """

    __slots__ = ("_inner", "_write_stream")

    def __init__(self, inner: _InboundItems, write_stream: _OutboundMessages) -> None:
        """Relay ``inner``, writing each refusal to ``write_stream``, the server's own output."""
        self._inner = inner
        self._write_stream = write_stream

    @property
    def last_context(self) -> contextvars.Context | None:
        """The sender context the relayed stream carried with its last item."""
        # The SDK's server loop restores the sender context of any stream that carries one.
        return self._inner.last_context

    async def receive(self) -> SessionMessage | Exception:
        """Return the next item the server can serve, having answered every malformed line before it."""
        from mcp.shared.message import SessionMessage

        while True:
            item = await self._inner.receive()
            refusal = _refusal_of(item)
            if refusal is None:
                return item
            await self._write_stream.send(SessionMessage(refusal))

    async def aclose(self) -> None:
        """Close the relayed stream."""
        await self._inner.aclose()

    def __aiter__(self) -> MalformedLineAnsweringStream:
        """Iterate the relayed items."""
        return self

    async def __anext__(self) -> SessionMessage | Exception:
        """Return the next relayed item; the end of input ends the iteration."""
        try:
            return await self.receive()
        except anyio.EndOfStream:
            raise StopAsyncIteration from None

    async def __aenter__(self) -> Self:
        """Enter as the stream itself."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        """Close the relayed stream on leaving."""
        await self.aclose()
        return None


def _refusal_of(item: object) -> JSONRPCError | None:
    """The JSON-RPC error answering a line the stdio reader could not read as a message, or ``None`` to serve it."""
    from mcp.types import INVALID_REQUEST, PARSE_ERROR, ErrorData, JSONRPCError
    from pydantic import ValidationError

    if not isinstance(item, ValidationError):
        return None
    errors = item.errors()
    if all(error["type"] == "json_invalid" for error in errors):
        return JSONRPCError(jsonrpc="2.0", id=None, error=ErrorData(code=PARSE_ERROR, message=_PARSE_ERROR_MESSAGE))
    return JSONRPCError(
        jsonrpc="2.0",
        id=_readable_request_id(errors),
        error=ErrorData(code=INVALID_REQUEST, message=_INVALID_REQUEST_MESSAGE),
    )


def _readable_request_id(errors: list[ErrorDetails]) -> RequestId | None:
    """The id of a JSON object that failed as every message shape, if it carries a string or integer id.

    The reader keeps only the validation errors, not the line. A field missing
    from one message shape carries the whole top-level object as its input,
    so that object, when present, is where the id is read.
    """
    for error in errors:
        if error["type"] != "missing" or len(error["loc"]) != 2:
            continue
        message = error["input"]
        if not isinstance(message, dict):
            continue
        request_id = cast("dict[str, object]", message).get("id")
        if isinstance(request_id, str) or (isinstance(request_id, int) and not isinstance(request_id, bool)):
            return request_id
        return None
    return None


def serve_until_orderly_shutdown(serve_transport: Callable[[], object]) -> None:
    """Release shared authority only after the stdio transport returns normally."""
    serve_transport()
    release_bundled_indexed_authority()
