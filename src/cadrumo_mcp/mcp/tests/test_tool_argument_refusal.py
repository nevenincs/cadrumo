"""A call with an argument its tool does not take is told which one, and which the tool takes."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import uuid4

import pytest

from cadrumo_client.transport.frontend_client import FrontendClient

from ..protocol_contract import MCP_TOOL_CATALOGUE
from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice
from .notices import default_notice, integer_refusal
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


async def _call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    client = ObservedClient(uuid4(), auth_registry())
    adapter = RuntimeMcpAdapter(profile_id=client.profile_id, client=cast(FrontendClient, client))
    try:
        return await adapter.call(tool, arguments)
    finally:
        await adapter.close()


@pytest.mark.anyio
async def test_describe_given_an_operation_id_says_to_use_definition_id() -> None:
    reply = await _call("describe", {"operation_id": observed_operation_id()})

    assert (reply["outcome"], reply["code"]) == ("refused", "invalid_request")
    assert reply["faults"] == [
        {
            "location": ["definition_id"],
            "type": "missing",
            "message": default_notice(McpNotice.FIELD_REQUIRED),
        },
        {
            "location": ["operation_id"],
            "type": "extra_forbidden",
            "message": default_notice(McpNotice.DEFINITION_ID_NAMES_OPERATION),
        },
    ]
    assert "definition_id" in reply["arguments"]


@pytest.mark.anyio
async def test_an_argument_no_tool_declares_is_not_repeated() -> None:
    reply = await _call("describe", {"definition_id": "ledger.list", "private-name": "private-value"})

    assert [(fault["location"], fault["type"]) for fault in reply["faults"]] == [([], "extra_forbidden")]
    assert "private" not in json.dumps(reply)


@pytest.mark.anyio
async def test_a_wait_beyond_the_limit_names_the_field_and_the_limit_its_tool_declares() -> None:
    declared = next(schema for name, _key, schema in MCP_TOOL_CATALOGUE if name == "execute")["properties"]
    beyond = declared["wait_seconds"]["maximum"] + 1

    reply = await _call("execute", {"definition_id": "ledger.list", "payload": {}, "wait_seconds": beyond})

    assert reply == integer_refusal("execute", "wait_seconds")
    message = reply["faults"][0]["message"]
    assert "wait_seconds" in message and str(declared["wait_seconds"]["maximum"]) in message
