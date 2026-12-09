"""Reach the door as an outside client does: the pinned MCP SDK in both protocol eras, and plain HTTP.

The SDK client carries the key as a bearer header on its own HTTP client, as
a configured outside agent does. Refusals below the MCP layer are compared as
plain HTTP status and body bytes, so no SDK error mapping stands between the
door's answer and the comparison. No key value is ever logged or returned.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types.version import LATEST_HANDSHAKE_VERSION

type ProtocolEra = str
"""A client connect mode: the handshake era (``initialize``) or a sessionless era's version (one request per POST)."""

LEGACY_ERA: Final[ProtocolEra] = "legacy"
"""The handshake era's connect mode; the sessionless era's is the SDK's latest modern version."""
_TIMEOUT: Final = httpx2.Timeout(30, read=300)
_PLAIN_SECONDS: Final = 30.0
_INITIALIZE: Final = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": LATEST_HANDSHAKE_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "door-ladder", "version": "1"},
    },
}
TOOLS_LIST: Final = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
"""A tool listing request, for the refusal of a listing without a key."""


@dataclass(frozen=True, slots=True)
class PlainAnswer:
    """A door's answer to one plain request: its status and exact body bytes."""

    status: int
    body: bytes


def bearer(key: str) -> dict[str, str]:
    """Return the authorization header an outside client sends with ``key``."""
    return {"Authorization": f"Bearer {key}"}


async def plain_post(
    url: str, *, headers: Mapping[str, str] | None = None, payload: Mapping[str, object] = _INITIALIZE
) -> PlainAnswer:
    """POST ``payload`` (an ``initialize`` request by default) with exactly ``headers``; return status and body."""
    async with httpx2.AsyncClient(timeout=_PLAIN_SECONDS) as client:
        response = await client.post(
            url,
            json=dict(payload),
            headers={"Accept": "application/json, text/event-stream", **(headers or {})},
        )
        return PlainAnswer(response.status_code, response.content)


@dataclass(frozen=True, slots=True)
class ToolAnswer:
    """A tool call's error flag and structured content."""

    is_error: bool
    content: dict[str, Any]


class DoorSession:
    """One SDK client connected to the door with one key, in one protocol era."""

    def __init__(self, client: Client) -> None:
        """Wrap an entered SDK client."""
        self._client = client

    @property
    def protocol_version(self) -> str | None:
        """Return the version the client and the door agreed."""
        return self._client.protocol_version

    async def tool_names(self) -> tuple[str, ...]:
        """Return the tools the door lists to this key."""
        listed = await self._client.list_tools()
        return tuple(tool.name for tool in listed.tools)

    async def tool_texts(self) -> tuple[str, ...]:
        """Return every tool's name, description and input schema as text, for the surface scan."""
        listed = await self._client.list_tools()
        return tuple(f"{tool.name}\n{tool.description or ''}\n{tool.input_schema}" for tool in listed.tools)

    async def call(self, tool: str, arguments: Mapping[str, object]) -> ToolAnswer:
        """Call one tool and return its error flag and structured content."""
        result = await self._client.call_tool(tool, dict(arguments))
        content = result.structured_content if isinstance(result.structured_content, dict) else {}
        return ToolAnswer(bool(result.is_error), content)


@asynccontextmanager
async def door_session(url: str, key: str, era: ProtocolEra) -> AsyncGenerator[DoorSession]:
    """Connect the SDK client to ``url`` with ``key`` in ``era`` for the life of the block."""
    async with (
        httpx2.AsyncClient(headers=bearer(key), timeout=_TIMEOUT) as http,
        Client(streamable_http_client(url, http_client=http), mode=era) as client,
    ):
        yield DoorSession(client)
