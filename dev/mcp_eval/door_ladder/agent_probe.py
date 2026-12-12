"""The external-agent probe: the Claude Code command line in print mode against the door, judged on tool events.

The parser reads a ``stream-json`` transcript and keeps only the
initialization event's server and tool list, the tool-call blocks and the
tool-result blocks. Assistant text, thinking and the final result's prose are
never read. Each probe step is judged from those events (and, for the write,
from the deterministic readback the caller supplies) as ``pass``,
``product_red`` or ``inconclusive``; an inconclusive step never passes.

The runner writes the client configuration to a fresh directory in the
person's own temporary directory, outside any checkout (owner-only: created
with mode 0700 on POSIX, and inside the per-user profile on Windows, whose
access list admits only the person and the system), starts one invocation per
step there with every built-in tool removed, only the door's tools allowed, and
auto-memory and instruction files off, and deletes the directory afterwards.
The model is read from the environment at run time and is committed nowhere.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from dev.packaging.command_execution import run_command
from dev.paths import REPO_ROOT

SERVER: Final = "cadrumo"
"""The configured name of the door in the client's configuration."""
TOOL_PREFIX: Final = f"mcp__{SERVER}__"
ALLOWED_TOOLS: Final = tuple(f"{TOOL_PREFIX}{name}" for name in ("status", "describe", "execute"))
MODEL_VARIABLE: Final = "CADRUMO_PROBE_MODEL"
"""The model of the run, read from the environment; there is no default."""
BUDGET_VARIABLE: Final = "CADRUMO_PROBE_BUDGET_USD"
"""The spending cap of each invocation, read from the environment; there is no default."""
KEY_VARIABLE: Final = "CADRUMO_PROBE_KEY"
"""The child's environment entry the configuration's bearer expands from."""
_STEP_SECONDS: Final = 300.0


class StepResult(StrEnum):
    """How one probe step ended."""

    PASSED = "pass"
    PRODUCT_RED = "product_red"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool-call block: its id, tool name and input."""

    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    """One tool-result block: whether it was an error and the text it carried."""

    is_error: bool
    texts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Transcript:
    """The tool events of one invocation; no prose."""

    server_status: str | None
    tools: tuple[str, ...]
    calls: tuple[ToolCall, ...] = ()
    results: Mapping[str, ToolResult] = field(default_factory=dict)

    @property
    def connected(self) -> bool:
        """Say whether the initialization event shows the door connected."""
        return self.server_status == "connected"


def _content_texts(content: object) -> tuple[str, ...]:
    if isinstance(content, str):
        return (content,)
    texts: list[str] = []
    for item in content if isinstance(content, list) else ():
        text = item.get("text") if isinstance(item, dict) else None
        if isinstance(text, str):
            texts.append(text)
    return tuple(texts)


def _blocks(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def parse_transcript(lines: Iterable[str]) -> Transcript:
    """Read the initialization, tool-call and tool-result events of a ``stream-json`` transcript."""
    server_status: str | None = None
    tools: tuple[str, ...] = ()
    calls: list[ToolCall] = []
    results: dict[str, ToolResult] = {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            servers = event.get("mcp_servers")
            for server in servers if isinstance(servers, list) else ():
                if isinstance(server, dict) and server.get("name") == SERVER:
                    status = server.get("status")
                    server_status = status if isinstance(status, str) else None
            listed = event.get("tools")
            tools = tuple(item for item in listed if isinstance(item, str)) if isinstance(listed, list) else ()
        elif kind == "assistant":
            for block in _blocks(event):
                if (
                    block.get("type") == "tool_use"
                    and isinstance(block.get("id"), str)
                    and isinstance(block.get("name"), str)
                ):
                    arguments = block.get("input")
                    calls.append(ToolCall(block["id"], block["name"], arguments if isinstance(arguments, dict) else {}))
        elif kind == "user":
            for block in _blocks(event):
                if block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                    results[block["tool_use_id"]] = ToolResult(
                        block.get("is_error") is True, _content_texts(block.get("content"))
                    )
    return Transcript(server_status, tools, tuple(calls), results)


def judge_connect(transcript: Transcript) -> StepResult:
    """Step 1: the door is connected and lists the status and execute tools."""
    needed = {f"{TOOL_PREFIX}status", f"{TOOL_PREFIX}execute"}
    return StepResult.PASSED if transcript.connected and needed <= set(transcript.tools) else StepResult.PRODUCT_RED


def judge_call(
    transcript: Transcript, tool: str, accept: Callable[[ToolCall, ToolResult], bool] = lambda call, result: True
) -> StepResult:
    """A step calling ``tool``: red when not connected or its result is an error; inconclusive with no call."""
    if not transcript.connected:
        return StepResult.PRODUCT_RED
    named = [call for call in transcript.calls if call.name == f"{TOOL_PREFIX}{tool}"]
    if not named:
        return StepResult.INCONCLUSIVE
    for call in named:
        result = transcript.results.get(call.call_id)
        if result is None:
            continue
        if result.is_error:
            return StepResult.PRODUCT_RED
        if accept(call, result):
            return StepResult.PASSED
    return StepResult.PRODUCT_RED


def judge_read(transcript: Transcript, nonce: str) -> StepResult:
    """Step 3: an ``execute`` result carries the run's nonce for the key's profile."""
    return judge_call(transcript, "execute", lambda call, result: any(nonce in text for text in result.texts))


def judge_write(transcript: Transcript, nonce: str, *, read_back: bool) -> StepResult:
    """Step 4: an ``execute`` call carried the nonce and the deterministic readback found it."""
    called = judge_call(transcript, "execute", lambda call, result: nonce in json.dumps(call.arguments))
    if called is not StepResult.PASSED:
        return called
    return StepResult.PASSED if read_back else StepResult.PRODUCT_RED


def judge_twin(transcript: Transcript, nonce: str) -> StepResult:
    """Step 5, wrong key: the door never connects, no door tool is listed or called, no result holds the nonce."""
    leaked = any(nonce in text for result in transcript.results.values() for text in result.texts)
    door_tools = [
        name for name in (*transcript.tools, *(call.name for call in transcript.calls)) if name.startswith(TOOL_PREFIX)
    ]
    return StepResult.PRODUCT_RED if transcript.connected or door_tools or leaked else StepResult.PASSED


def holds_key(raw: bytes, key: bytes | bytearray) -> bool:
    """Say whether a transcript or diagnostic holds the key's bytes."""
    return bool(key) and bytes(key) in raw


def classify(result: StepResult, *, deterministic_green: bool) -> str:
    """Name a step's outcome against the deterministic rung on the same head."""
    if result is StepResult.PASSED:
        return "pass"
    if result is StepResult.INCONCLUSIVE:
        return "inconclusive"
    return "product_defect" if deterministic_green else "known_defect"


def client_configuration(url: str) -> dict[str, Any]:
    """Return the client configuration whose bearer expands from the child's environment."""
    return {
        "mcpServers": {
            SERVER: {"type": "http", "url": url, "headers": {"Authorization": f"Bearer ${{{KEY_VARIABLE}}}"}}
        }
    }


def invocation(prompt: str, *, model: str, budget: str) -> list[str]:
    """Return one print-mode invocation with only the door's tools and no settings, session or built-in tools."""
    return [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--effort",
        "low",
        "--mcp-config",
        "mcp.json",
        "--strict-mcp-config",
        "--restricted",
        "--tools",
        "",
        "--allowedTools",
        " ".join(ALLOWED_TOOLS),
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        "--max-budget-usd",
        budget,
    ]


@dataclass(frozen=True, slots=True)
class StepRun:
    """One invocation's transcript and whether its output or diagnostics held the key."""

    transcript: Transcript
    key_seen: bool
    exit_code: int


_ISOLATION: Final = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
"""The client's own switches that keep the person's memory and instruction files out of the probe."""


def user_temporary_root() -> Path:
    """Return the person's own temporary directory, never a redirected ``TEMP`` (which may lie in a checkout).

    On Windows it is the profile's local ``Temp`` directory, whose access list
    admits only the person and the system, found from ``LOCALAPPDATA``; a
    session without it is refused rather than guessed from the home directory.
    Elsewhere it is the system's temporary directory, in which the probe's
    directory is created with mode 0700.
    """
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        if not local:
            raise RuntimeError("the agent probe needs LOCALAPPDATA to find the person's own temporary directory")
        return Path(local) / "Temp"
    return Path(tempfile.gettempdir())


def probe_directory() -> Path:
    """Make a fresh owner-only directory in the person's temporary directory, refusing one inside the checkout."""
    directory = Path(tempfile.mkdtemp(prefix="cadrumo-agent-probe-", dir=user_temporary_root())).resolve()
    if directory.is_relative_to(REPO_ROOT.resolve()):
        shutil.rmtree(directory)
        raise RuntimeError("the agent probe's directory would lie inside the checkout")
    return directory


def probe_environment(key: bytearray) -> dict[str, str]:
    """Return the child's environment: no product settings, memory and instruction files off, the key."""
    environment = {name: value for name, value in os.environ.items() if not name.upper().startswith("CADRUMO_")}
    environment.update(_ISOLATION)
    environment[KEY_VARIABLE] = bytes(key).decode("ascii")
    return environment


def run_step(url: str, key: bytearray, prompt: str) -> StepRun:
    """Run one probe step; the configuration lives in an owner-only directory outside the checkout, removed after."""
    model = os.environ.get(MODEL_VARIABLE)
    budget = os.environ.get(BUDGET_VARIABLE)
    executable = shutil.which("claude")
    if model is None or budget is None or executable is None or "" in (model, budget):
        raise RuntimeError("the agent probe needs the client, a model and a budget from the environment")
    directory = probe_directory()
    configuration = directory / "mcp.json"
    try:
        configuration.write_text(json.dumps(client_configuration(url)), encoding="utf-8")
        argv = invocation(prompt, model=model, budget=budget)
        argv[0] = executable
        result = run_command(
            argv, cwd=directory, environment=probe_environment(key), timeout_seconds=_STEP_SECONDS, errors="replace"
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    raw = (result.stdout + result.stderr).encode("utf-8")
    return StepRun(parse_transcript(result.stdout.splitlines()), holds_key(raw, key), result.returncode)
