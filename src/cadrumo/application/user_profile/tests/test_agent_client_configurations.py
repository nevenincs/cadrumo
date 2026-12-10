"""The ready-made client configurations: each client's own file, read back by that format's own parser."""

from __future__ import annotations

import json
import tomllib

import pytest

from ..agent_client_configurations import CODEX_KEY_VARIABLE, client_configurations_member, door_url

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_KEY = b"cdk_Synthetic-key_0123456789abcdefABCDEF"


def _configurations(address: str, port: int) -> dict[str, str]:
    reply = json.loads(b"{" + client_configurations_member(_KEY, address=address, port=port) + b"}")
    assert isinstance(reply, dict)
    configurations = reply["configurations"]
    assert isinstance(configurations, dict) and all(isinstance(text, str) for text in configurations.values())
    return {str(client): str(text) for client, text in configurations.items()}


def test_each_client_reads_its_own_file_with_the_door_and_the_key() -> None:
    configurations = _configurations("127.0.0.1", 23745)
    bearer = {"Authorization": f"Bearer {_KEY.decode()}"}
    assert list(configurations) == ["claude_code", "codex", "cursor"]
    assert json.loads(configurations["claude_code"]) == {
        "mcpServers": {"cadrumo": {"type": "http", "url": "http://127.0.0.1:23745/mcp", "headers": bearer}}
    }
    assert tomllib.loads(configurations["codex"]) == {
        "mcp_servers": {"cadrumo": {"url": "http://127.0.0.1:23745/mcp", "bearer_token_env_var": CODEX_KEY_VARIABLE}}
    }
    assert _KEY.decode() not in configurations["codex"]
    assert json.loads(configurations["cursor"]) == {
        "mcpServers": {"cadrumo": {"url": "http://127.0.0.1:23745/mcp", "headers": bearer}}
    }


def test_an_ipv6_address_is_bracketed_and_the_port_is_the_one_given() -> None:
    configurations = _configurations("fe80:0::1", 24001)
    assert tomllib.loads(configurations["codex"])["mcp_servers"]["cadrumo"]["url"] == "http://[fe80::1]:24001/mcp"
    assert json.loads(configurations["cursor"])["mcpServers"]["cadrumo"]["url"] == "http://[fe80::1]:24001/mcp"


@pytest.mark.parametrize("address", ["localhost", "127.0.0.1/mcp", '1.2.3.4"]'])
def test_an_address_that_is_not_an_ip_address_is_refused(address: str) -> None:
    with pytest.raises(ValueError, match="does not appear to be an IPv4 or IPv6 address"):
        door_url(address, 23745)
