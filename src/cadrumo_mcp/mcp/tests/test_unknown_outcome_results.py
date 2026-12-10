"""A result whose effect is not known is a normal result that says so; a refusal is still an error.

A host or a model commonly repeats a call that came back as an error, and a
repeat of a write that may already have committed can commit it twice. So an
unknown outcome is answered without the error mark, and its document says that
the outcome is not known, that the call is not to be repeated, and what to read
instead. The transports here lose their replies on purpose; the classification
and the wording under test are the server's own.
"""

from __future__ import annotations

import json
from typing import cast, override
from uuid import uuid4

import pytest
from mcp.types import CallToolResult, TextContent

from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationSuccessV1,
)
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo_client.contracts.contracts import RefusalCode
from cadrumo_client.transport.frontend_client import FrontendClient

from ..protocol_contract import UNKNOWN_OUTCOME_MEMBER, has_refusal, mcp_tool_catalogue, unknown_outcome_notice
from ..runtime_adapter import RuntimeMcpAdapter
from ..served_words import McpNotice, notice
from ..server import build_server
from .notices import default_notice
from .session import connected_server_and_client_session
from .test_result_page_tool import ObservedClient, auth_registry, observed_operation_id

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]


def _english_instruction(reply: dict[str, object]) -> str | None:
    """The unknown-outcome instruction a reply is given, in the English source of its notice."""
    found = unknown_outcome_notice(reply)
    return None if found is None else notice(found[0], "en", **found[1])


_DEADLINE = RefusalCode.TIMEOUT.value


def _document(called: CallToolResult) -> dict[str, object]:
    """Return a result's document, having checked that its text block carries the same one."""
    assert called.structured_content is not None
    (block,) = called.content
    assert isinstance(block, TextContent) and json.loads(block.text) == called.structured_content
    return cast("dict[str, object]", called.structured_content)


class _UnsettledClient(ObservedClient):
    """A lease whose runtime observes one operation in the state a test names."""

    lifecycle = OperationLifecycle.TERMINAL
    condition: OperationTerminalCondition | None = OperationTerminalCondition.SUCCEEDED
    effect = OperationEffect.NONE

    @override
    def _settled(self) -> OperationObservationSuccessV1:
        settled = super()._settled()
        succeeded = self.condition is OperationTerminalCondition.SUCCEEDED
        projection = OperationPublicProjectionV1.model_validate(
            settled.projection.model_dump()
            | {
                "lifecycle": self.lifecycle,
                "terminal_condition": self.condition,
                "effect": self.effect,
                "result_ref": settled.projection.result_ref if succeeded else None,
            }
        )
        return OperationObservationSuccessV1(projection=projection, event_page=settled.event_page)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("lifecycle", "condition", "effect", "told"),
    [
        (OperationLifecycle.SETTLING, None, OperationEffect.NONE, McpNotice.SETTLING),
        (
            OperationLifecycle.TERMINAL,
            OperationTerminalCondition.INTERRUPTED,
            OperationEffect.UNKNOWN,
            McpNotice.EFFECT_UNKNOWN,
        ),
        (OperationLifecycle.TERMINAL, OperationTerminalCondition.SUCCEEDED, OperationEffect.NONE, None),
    ],
    ids=["settling", "effect-unknown", "settled"],
)
async def test_an_observation_of_an_unsettled_or_unknown_effect_says_so_and_is_no_error(
    lifecycle: OperationLifecycle,
    condition: OperationTerminalCondition | None,
    effect: OperationEffect,
    told: McpNotice | None,
) -> None:
    profile_id = uuid4()
    client = _UnsettledClient(profile_id, auth_registry())
    client.lifecycle, client.condition, client.effect = lifecycle, condition, effect
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    request = OperationObservationRequestV1(operation_id=observed_operation_id(), after_cursor=0, page_limit=10)
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            observed = await sdk.call_tool("observe", {"observation": request.model_dump(mode="json")})
    finally:
        await adapter.close()

    document = _document(observed)
    assert observed.is_error is False and document["outcome"] == "reply"
    next_call = cast("dict[str, object]", document["next_call"])
    assert next_call["tool"] == ("result" if lifecycle is OperationLifecycle.TERMINAL else "observe")
    assert observed_operation_id() in json.dumps(next_call)
    if told is None:
        assert UNKNOWN_OUTCOME_MEMBER not in document
    else:
        # Worded in the language the connection serves, which a profile storing none takes from the settings.
        assert document[UNKNOWN_OUTCOME_MEMBER] == default_notice(told)
        assert "Do not submit it again" in notice(told, "en")


@pytest.mark.anyio
async def test_compact_observation_keeps_terminal_truth_and_returns_an_executable_result_read() -> None:
    profile_id = uuid4()
    client = _UnsettledClient(profile_id, auth_registry())
    adapter = RuntimeMcpAdapter(profile_id=profile_id, client=cast(FrontendClient, client))
    request = OperationObservationRequestV1(operation_id=observed_operation_id(), after_cursor=0, page_limit=1)
    try:
        async with connected_server_and_client_session(build_server(adapter)) as sdk:
            full = _document(await sdk.call_tool("observe", {"observation": request.model_dump(mode="json")}))
            compact = _document(
                await sdk.call_tool("observe", {"observation": request.model_dump(mode="json"), "compact": True})
            )
            next_call = cast("dict[str, object]", compact["next_call"])
            result = await sdk.call_tool(str(next_call["tool"]), cast("dict[str, object]", next_call["arguments"]))
    finally:
        await adapter.close()
    assert not result.is_error
    assert len(json.dumps(compact)) < len(json.dumps(full))
    compact_json = json.dumps(compact)
    assert 'definition_contract"' not in compact_json and "event_page" not in compact_json
    assert "result_ref" not in compact_json
    for field in ("terminal_condition", "pending_interaction", "effect", "failure_error_code"):
        assert field in compact_json


@pytest.mark.parametrize(
    ("reply", "reads_with"),
    [
        ({"outcome": "unresolved", "code": _DEADLINE, "request_id": "r", "definition_id": "d"}, "idempotency_key"),
        ({"outcome": "unresolved", "code": "failed", "operation_id": "o"}, "operation_id with observe"),
        ({"outcome": "unresolved", "code": "unavailable", "request_id": "r"}, "tell the person"),
        (
            {"outcome": "submitted", "receipt": {"operation_id": "o"}, "start": {"outcome": "unresolved", "code": "c"}},
            "receipt.operation_id",
        ),
    ],
    ids=["lost-submission", "known-operation", "request-only", "lost-start"],
)
def test_every_unknown_outcome_is_no_refusal_and_says_not_to_repeat_and_what_to_read(
    reply: dict[str, object], reads_with: str
) -> None:
    instruction = _english_instruction(reply)

    assert has_refusal(reply) is False
    assert instruction is not None and "not known" in instruction and "Do not repeat this call" in instruction
    assert reads_with in instruction


@pytest.mark.parametrize(
    "reply",
    [
        {"outcome": "refused", "code": "invalid_request"},
        {
            "outcome": "submitted",
            "receipt": {"operation_id": "o"},
            "start": {"outcome": "refused", "code": "c"},
        },
        {"outcome": "reply", "reply": {"kind": "access_refusal", "code": "operation_denied"}},
        {"outcome": "reply", "document": {"outcome": "refused", "code": "operation_not_successful"}},
    ],
    ids=["refused", "refused-step", "access-refusal", "refused-document"],
)
def test_a_refusal_is_still_an_error_and_carries_no_unknown_outcome(reply: dict[str, object]) -> None:
    assert has_refusal(reply) is True
    assert _english_instruction(reply) is None


def test_the_tools_that_can_answer_unresolved_say_it_is_no_error_and_what_makes_a_repeat_safe() -> None:
    described = {name: description for name, description, _schema in mcp_tool_catalogue("en")}

    for name in ("execute",):
        assert "unresolved is not an error" in described[name], name
        assert "Do not repeat a call that answered so" in described[name], name
    assert "idempotency_key is optional, and giving one makes a repeat safe" in described["execute"]
    assert "two identical calls run twice" in described["execute"]
