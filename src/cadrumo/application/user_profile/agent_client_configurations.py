"""Ready-made outside-agent client configurations for the network door, rendered beside the key they carry.

Each configuration is the text of the client's own file, ready to paste: Claude
Code's ``mcpServers`` JSON, Codex's ``~/.codex/config.toml`` table and Cursor's
``.cursor/mcp.json``. Claude Code and Cursor carry the key in an
``Authorization: Bearer`` header. Codex reads its bearer token from the
environment variable :data:`CODEX_KEY_VARIABLE`, so its text names the variable
and never holds the key. The rendering is only ever a member of the one-shot
secret reply; the key enters it as bytes and is never copied into a string.
"""

from __future__ import annotations

import ipaddress
import json
from typing import Final

DOOR_SERVER_NAME: Final = "cadrumo"
"""The server name each client lists the door under."""

DOOR_PATH: Final = "/mcp"
"""The door's MCP endpoint path."""

DOOR_DEFAULT_ADDRESS: Final = "127.0.0.1"
"""The address a configuration names when the person chooses none: this computer."""

CODEX_KEY_VARIABLE: Final = "CADRUMO_MCP_KEY"
"""The environment variable Codex reads the key from, as ``bearer_token_env_var``."""

_KEY: Final = "@@cadrumo-key@@"
"""Stands for the key while a configuration is a template; it cannot occur in an address or a port."""


def canonical_door_address(address: str) -> str:
    """Return the IP address in its canonical text, refusing anything that is not one."""
    return str(ipaddress.ip_address(address))


def door_url(address: str, port: int) -> str:
    """The door's URL at ``address`` and ``port``; an IPv6 address is bracketed."""
    host = canonical_door_address(address)
    if isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address):
        host = f"[{host}]"
    return f"http://{host}:{port}{DOOR_PATH}"


def _json_file(entry: dict[str, object]) -> str:
    return json.dumps({"mcpServers": {DOOR_SERVER_NAME: entry}}, indent=2) + "\n"


def _templates(url: str) -> dict[str, str]:
    """Each client's file text, with :data:`_KEY` where the key goes, keyed in canonical order."""
    bearer = {"Authorization": f"Bearer {_KEY}"}
    return {
        "claude_code": _json_file({"type": "http", "url": url, "headers": bearer}),
        "codex": (
            f"[mcp_servers.{DOOR_SERVER_NAME}]\n"
            f"url = {json.dumps(url)}\n"
            f"bearer_token_env_var = {json.dumps(CODEX_KEY_VARIABLE)}\n"
        ),
        "cursor": _json_file({"url": url, "headers": bearer}),
    }


def client_configurations_member(key: bytes | bytearray, *, address: str, port: int) -> bytearray:
    """Encode the ``"configurations"`` member of the secret reply, with ``key`` spliced in as bytes.

    The key string is URL-safe ASCII, so it needs no escaping inside a JSON
    string. Every other character is escaped once, as JSON string content.
    """
    member = bytearray(b'"configurations":{')
    for index, (client, template) in enumerate(_templates(door_url(address, port)).items()):
        if index:
            member += b","
        member += json.dumps(client).encode("ascii") + b':"'
        for part_index, part in enumerate(template.split(_KEY)):
            if part_index:
                member += key
            member += json.dumps(part)[1:-1].encode("ascii")
        member += b'"'
    member += b"}"
    return member


__all__ = [
    "CODEX_KEY_VARIABLE",
    "DOOR_DEFAULT_ADDRESS",
    "DOOR_PATH",
    "DOOR_SERVER_NAME",
    "canonical_door_address",
    "client_configurations_member",
    "door_url",
]
