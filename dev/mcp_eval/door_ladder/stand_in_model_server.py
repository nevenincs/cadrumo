"""A deterministic stand-in for llama-server in router mode, for the service-tree probe; never packaged.

It listens on the loopback address Cadrumo hands the bundled agent for its
local llama.cpp lane and emulates the part of llama-server's public HTTP API
that lane reads, by llama.cpp's own names:

- ``GET /models``: ``data[]`` rows with ``id``, ``aliases``, ``path``,
  ``status.value`` (``loaded``) and ``status.args`` (the instance's launch
  arguments, naming ``--ctx-size``);
- ``POST /models/load``: ``{"success": true}`` for a listed model;
- ``GET /props``: ``build_info`` and ``default_generation_settings.n_ctx``;
- ``GET /health``: ``{"status": "ok"}``;
- ``POST /v1/chat/completions``: an OpenAI-compatible chat completion, streamed
  as ``data:`` events with a final ``usage`` event and ``data: [DONE]`` when
  ``stream`` is set.

Two harness facts: the stand-in presents its own model, ``door-ladder-stand-in``,
which the agent's packaged model metadata does not name, so the agent judges it
only by what the router lists; and it lists that model as launched with
``--ctx-size 32768``. Every packaged model is declared at a smaller context
than the hosted agent's first request with the Cadrumo tools mounted, so a
packaged model's name would be refused before the router is asked.

The reply is fixed: one call to the offered tool whose name ends in
``status``, and, once a tool result is in the conversation, a final message.
It decides nothing about Cadrumo; the probe judges admission from the runtime.
A holding record keeps the reply that follows a tool result until released,
so the tool server is still running while the probe reads the runtime.
Each request is recorded by method, path, model and offered tool names; the
status tool's result is kept as secondary evidence only.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final, override

MODEL_ID: Final = "door-ladder-stand-in"
FINAL_TEXT: Final = "status read"
CONTEXT_SIZE: Final = 32768
_BUILD: Final = "door-ladder-stand-in"
HOLD_SECONDS: Final = 180.0
_USAGE: Final = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}


@dataclass(slots=True)
class ModelRecord:
    """What the agent asked the stand-in, in arrival order, and what it presents."""

    port: int = 0
    presented: list[str] = field(default_factory=lambda: [MODEL_ID])
    requests: list[dict[str, object]] = field(default_factory=list)
    status_results: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)
    holding: bool = False
    result_seen: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def add(self, entry: dict[str, object]) -> None:
        """Append one request's record."""
        with self.lock:
            self.requests.append(entry)

    def names(self) -> list[str]:
        """The model names presented now."""
        with self.lock:
            return list(self.presented)


def _tool_names(body: Mapping[str, Any]) -> list[str]:
    names: list[str] = []
    for tool in body.get("tools") or ():
        function = tool.get("function") if isinstance(tool, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if isinstance(name, str):
            names.append(name)
    return names


def _tool_results(body: Mapping[str, Any]) -> list[str]:
    results: list[str] = []
    for message in body.get("messages") or ():
        if not isinstance(message, dict) or message.get("role") != "tool":
            continue
        content = message.get("content")
        if isinstance(content, str):
            results.append(content)
        elif isinstance(content, list):
            results.extend(
                str(part["text"]) for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
    return results


def answer(body: Mapping[str, Any]) -> dict[str, Any]:
    """Return the assistant message: a status tool call first, a final message once a tool result is present."""
    if _tool_results(body):
        return {"role": "assistant", "content": FINAL_TEXT}
    status = next((name for name in _tool_names(body) if name.rsplit("_", 1)[-1] == "status"), None)
    if status is None:
        return {"role": "assistant", "content": "no status tool was offered"}
    # The full status names the session, by which the relayed result is tied to the mounted tool server.
    function = {"name": status, "arguments": json.dumps({"detail": "full"})}
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "call_status_1", "type": "function", "function": function}],
    }


def completion(body: Mapping[str, Any]) -> dict[str, Any]:
    """Return a whole chat completion for ``body``."""
    message = answer(body)
    return {
        "id": "chatcmpl-door-ladder",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": str(body.get("model") or MODEL_ID),
        "choices": [
            {"index": 0, "message": message, "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}
        ],
        "usage": dict(_USAGE),
    }


def chunks(body: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Return the same completion as stream events, the last carrying only the usage."""
    message = answer(body)
    base = {
        "id": "chatcmpl-door-ladder",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": str(body.get("model") or MODEL_ID),
    }
    if "tool_calls" in message:
        delta = {"role": "assistant", "tool_calls": [{"index": 0, **message["tool_calls"][0]}]}
        finish = "tool_calls"
    else:
        delta = {"role": "assistant", "content": message["content"]}
        finish = "stop"
    yield {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
    yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
    yield {**base, "choices": [], "usage": dict(_USAGE)}


def models(presented: list[str]) -> dict[str, Any]:
    """The router's model list for the ``presented`` names."""
    return {
        "object": "list",
        "data": [
            {
                "id": name,
                "aliases": [name],
                "path": f"{name}.gguf",
                "status": {"value": "loaded", "args": ["llama-server", "--ctx-size", str(CONTEXT_SIZE)]},
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            }
            for name in presented
        ],
    }


def props() -> dict[str, Any]:
    """The router's global properties, as far as the stand-in has any."""
    return {"build_info": _BUILD, "default_generation_settings": {"n_ctx": CONTEXT_SIZE}, "is_sleeping": False}


def _refusal(message: str) -> dict[str, Any]:
    return {"error": {"code": 404, "message": message, "type": "not_found_error"}}


def _handler(record: ModelRecord) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: object) -> None:
            return

        def _reply(self, status: int, document: object) -> None:
            payload = json.dumps(document).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            record.add({"method": "GET", "path": path})
            if path in {"/health", "/v1/health"}:
                self._reply(200, {"status": "ok"})
            elif path in {"/models", "/v1/models"}:
                self._reply(200, models(record.names()))
            elif path == "/props":
                self._reply(200, props())
            else:
                self._reply(404, _refusal("not served by the stand-in"))

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length") or 0)
            try:
                parsed = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                parsed = {}
            body: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
            record.add({"method": "POST", "path": path, "model": body.get("model"), "tools": _tool_names(body)})
            if path == "/models/load":
                if body.get("model") in record.names():
                    self._reply(200, {"success": True})
                else:
                    self._reply(404, _refusal("model not found"))
                return
            if path not in {"/v1/chat/completions", "/chat/completions"}:
                self._reply(404, _refusal("not served by the stand-in"))
                return
            results = _tool_results(body)
            with record.lock:
                record.status_results.extend(results)
            if results:
                record.result_seen.set()
                if record.holding:
                    # The turn stays open, and with it the tool server, until the probe has read the runtime.
                    record.release.wait(HOLD_SECONDS)
            if not body.get("stream"):
                self._reply(200, completion(body))
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for chunk in chunks(body):
                self.wfile.write(b"data: " + json.dumps(chunk).encode("utf-8") + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    return Handler


@contextmanager
def model_server(host: str, port: int) -> Generator[ModelRecord]:
    """Serve the stand-in on ``host:port`` for the duration of the block."""
    record = ModelRecord()
    server = ThreadingHTTPServer((host, port), _handler(record))
    record.port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield record
    finally:
        record.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
