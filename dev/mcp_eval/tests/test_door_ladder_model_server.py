"""The stand-in model server answers deterministically: one status tool call, then a final message."""

from __future__ import annotations

import json

import httpx2
import pytest

from dev.mcp_eval.door_ladder.stand_in_model_server import FINAL_TEXT, answer, model_server

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_TOOLS = [
    {"type": "function", "function": {"name": "cadrumo_describe", "parameters": {}}},
    {"type": "function", "function": {"name": "cadrumo_status", "parameters": {}}},
]


def test_the_first_answer_calls_the_status_tool_and_the_next_one_ends_the_turn() -> None:
    first = answer({"messages": [{"role": "user", "content": "go"}], "tools": _TOOLS})
    second = answer(
        {
            "messages": [
                {"role": "user", "content": "go"},
                {"role": "tool", "tool_call_id": "call_status_1", "content": '{"outcome":"status"}'},
            ],
            "tools": _TOOLS,
        }
    )

    assert [call["function"] for call in first["tool_calls"]] == [
        {"name": "cadrumo_status", "arguments": '{"detail": "full"}'}
    ]
    assert second == {"role": "assistant", "content": FINAL_TEXT}


def test_the_server_presents_its_models_and_keeps_the_status_result_as_secondary_evidence() -> None:
    with model_server("127.0.0.1", 0) as record, httpx2.Client(timeout=10) as client:
        record.presented[:] = ["m-0123456789abcdef"]
        port = record.port
        models = client.get(f"http://127.0.0.1:{port}/v1/models").json()
        streamed = client.post(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            json={"model": "m", "stream": True, "messages": [{"role": "user", "content": "go"}], "tools": _TOOLS},
        ).text
        client.post(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            json={"model": "m", "messages": [{"role": "tool", "content": "status-result"}], "tools": _TOOLS},
        )

    chunks = [json.loads(line[6:]) for line in streamed.splitlines() if line.startswith("data: {")]
    assert [entry["id"] for entry in models["data"]] == ["m-0123456789abcdef"]
    assert chunks[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "cadrumo_status"
    assert streamed.rstrip().endswith("data: [DONE]")
    assert record.status_results == ["status-result"]
    assert [entry["path"] for entry in record.requests] == [
        "/v1/models",
        "/v1/chat/completions",
        "/v1/chat/completions",
    ]
