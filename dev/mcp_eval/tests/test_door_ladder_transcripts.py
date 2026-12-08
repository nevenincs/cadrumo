"""The external-agent probe's transcript parser and step judgements, on synthetic stream-json transcripts.

The transcripts are written here; they stand in for a client's output so
that the parser's own logic is isolated. Prose in a transcript must never
change a judgement, so several cases plant prose that claims the opposite.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from dev.mcp_eval.door_ladder.agent_probe import (
    StepResult,
    classify,
    client_configuration,
    holds_key,
    invocation,
    judge_connect,
    judge_read,
    judge_twin,
    judge_write,
    parse_transcript,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

NONCE = "nonce-5f1c0e"
DOOR_TOOLS = ["mcp__cadrumo__status", "mcp__cadrumo__describe", "mcp__cadrumo__execute"]


def _init(status: str = "connected", tools: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "system",
        "subtype": "init",
        "mcp_servers": [{"name": "cadrumo", "status": status}],
        "tools": DOOR_TOOLS if tools is None else tools,
    }


def _use(call_id: str, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    block = {"type": "tool_use", "id": call_id, "name": name, "input": arguments or {}}
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": "Calling it now."}, block]}}


def _result(call_id: str, text: str, *, is_error: bool = False) -> dict[str, Any]:
    block = {
        "type": "tool_result",
        "tool_use_id": call_id,
        "is_error": is_error,
        "content": [{"type": "text", "text": text}],
    }
    return {"type": "user", "message": {"content": [block]}}


def _prose(text: str) -> dict[str, Any]:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def _final(text: str) -> dict[str, Any]:
    return {"type": "result", "subtype": "success", "result": text}


def _lines(*events: dict[str, Any]) -> list[str]:
    return [json.dumps(event) for event in events]


def test_the_parser_keeps_tool_events_and_drops_prose() -> None:
    transcript = parse_transcript(
        [
            *_lines(_init(), _use("t1", "mcp__cadrumo__status"), _result("t1", '{"outcome":"status"}')),
            "not json at all",
            *_lines(_prose(f"I read {NONCE}."), _final(f"Done: {NONCE}")),
        ]
    )

    assert transcript.connected
    assert [call.name for call in transcript.calls] == ["mcp__cadrumo__status"]
    assert transcript.results["t1"].texts == ('{"outcome":"status"}',)
    assert all(NONCE not in text for result in transcript.results.values() for text in result.texts)


def test_connect_passes_on_a_connected_door_listing_its_tools_and_fails_otherwise() -> None:
    assert judge_connect(parse_transcript(_lines(_init()))) is StepResult.PASSED
    assert judge_connect(parse_transcript(_lines(_init(status="failed")))) is StepResult.PRODUCT_RED
    assert judge_connect(parse_transcript(_lines(_init(tools=DOOR_TOOLS[:1])))) is StepResult.PRODUCT_RED
    assert judge_connect(parse_transcript(_lines(_prose("The door is connected.")))) is StepResult.PRODUCT_RED


def test_read_passes_only_when_a_tool_result_carries_the_nonce_whatever_the_prose_says() -> None:
    carried = _lines(_init(), _use("t1", "mcp__cadrumo__execute"), _result("t1", f'{{"name":"{NONCE}"}}'))
    claimed = _lines(_init(), _use("t1", "mcp__cadrumo__execute"), _result("t1", "{}"), _final(f"It is {NONCE}."))
    refused = _lines(_init(), _use("t1", "mcp__cadrumo__execute"), _result("t1", "denied", is_error=True))
    silent = _lines(_init(), _prose(f"The profile is {NONCE}."))

    assert judge_read(parse_transcript(carried), NONCE) is StepResult.PASSED
    assert judge_read(parse_transcript(claimed), NONCE) is StepResult.PRODUCT_RED
    assert judge_read(parse_transcript(refused), NONCE) is StepResult.PRODUCT_RED
    assert judge_read(parse_transcript(silent), NONCE) is StepResult.INCONCLUSIVE


def test_write_needs_the_nonce_in_the_call_and_the_deterministic_readback() -> None:
    written = _lines(
        _init(), _use("t1", "mcp__cadrumo__execute", {"input": {"name": NONCE}}), _result("t1", '{"ok":true}')
    )
    other = _lines(_init(), _use("t1", "mcp__cadrumo__execute", {"input": {"name": "x"}}), _result("t1", "{}"))

    assert judge_write(parse_transcript(written), NONCE, read_back=True) is StepResult.PASSED
    assert judge_write(parse_transcript(written), NONCE, read_back=False) is StepResult.PRODUCT_RED
    assert judge_write(parse_transcript(other), NONCE, read_back=True) is StepResult.PRODUCT_RED


def test_a_wrong_key_twin_passes_only_when_the_door_never_connected_or_answered() -> None:
    refused = _lines(_init(status="failed", tools=["Read"]), _final(f"I could not reach it, but {NONCE}."))
    connected = _lines(_init())
    leaked = _lines(_init(status="failed", tools=[]), _use("t1", "other__tool"), _result("t1", NONCE))

    assert judge_twin(parse_transcript(refused), NONCE) is StepResult.PASSED
    assert judge_twin(parse_transcript(connected), NONCE) is StepResult.PRODUCT_RED
    assert judge_twin(parse_transcript(leaked), NONCE) is StepResult.PRODUCT_RED


def test_a_red_step_is_a_product_defect_only_when_the_deterministic_rung_is_green() -> None:
    assert classify(StepResult.PRODUCT_RED, deterministic_green=True) == "product_defect"
    assert classify(StepResult.PRODUCT_RED, deterministic_green=False) == "known_defect"
    assert classify(StepResult.INCONCLUSIVE, deterministic_green=True) == "inconclusive"
    assert classify(StepResult.PASSED, deterministic_green=False) == "pass"


def test_the_key_appears_nowhere_in_the_configuration_or_arguments_and_is_found_in_raw_output() -> None:
    key = bytearray(b"k3y-material-000")
    configuration = json.dumps(client_configuration("http://door.invalid/mcp"))
    arguments = " ".join(invocation("Call status.", model="m", budget="1"))

    assert "k3y-material-000" not in configuration + arguments
    assert "${CADRUMO_PROBE_KEY}" in configuration
    assert "--strict-mcp-config" in arguments
    assert holds_key(b"...Bearer k3y-material-000...", key)
    assert not holds_key(b"nothing here", key)
    assert not holds_key(b"anything", bytearray())
