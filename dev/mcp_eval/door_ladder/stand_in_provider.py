"""A provider program that replaces only the model, for the service-tree probe; never packaged.

The bundled agent launches it as it launches a provider program, from a
directory the run admits for external programs. It records the names of the
arguments of each launch, never their values. When a launch hands it a tool
server mount in the provider's own configuration form (``--mcp-config``, a
file or an inline JSON document with ``mcpServers``), it starts the mount
named ``cadrumo`` exactly as given, completes the MCP handshake, calls the
``status`` tool and writes the server's raw JSON-RPC reply to its record. It
judges nothing: the probe reads the record. It then keeps the mount alive
until the probe releases it or a bound passes, so that the probe can read the
mount's process ancestry itself.

This file runs alone under the environment's interpreter in isolated mode and
imports only the standard library and the SDK's protocol version table.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

from mcp.types.version import LATEST_HANDSHAKE_VERSION

MOUNT_NAME = "cadrumo"
REPLY_SECONDS = 120.0
HOLD_SECONDS = 180.0


def records() -> Path:
    """Return the directory the probe reads: the one a sidecar beside the launcher names, else the launcher's."""
    launcher = Path(sys.argv[0]).resolve()
    sidecar = launcher.with_name("stand-in-records.txt")
    if sidecar.is_file():
        return Path(sidecar.read_text(encoding="utf-8").strip())
    return launcher.parent


def append(name: str, document: dict[str, object]) -> None:
    """Append one JSON line to a record file."""
    with (records() / name).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(document, sort_keys=True) + "\n")


def argument_names(arguments: list[str]) -> list[str]:
    """Return the option names of a launch; values are dropped."""
    return [argument.split("=", 1)[0] for argument in arguments if argument.startswith("-")]


def mount_configurations(arguments: list[str]) -> list[dict[str, object]]:
    """Return the ``mcpServers`` documents the launch hands over, from files or inline JSON."""
    documents: list[dict[str, object]] = []
    for index, argument in enumerate(arguments):
        values: list[str] = []
        if argument == "--mcp-config":
            for value in arguments[index + 1 :]:
                if value.startswith("-"):
                    break
                values.append(value)
        elif argument.startswith("--mcp-config="):
            values = [argument.split("=", 1)[1]]
        for value in values:
            text = value
            if not value.lstrip().startswith("{"):
                path = Path(value)
                if not path.is_file():
                    continue
                text = path.read_text(encoding="utf-8")
            try:
                document = json.loads(text)
            except ValueError:
                continue
            if isinstance(document, dict) and isinstance(document.get("mcpServers"), dict):
                documents.append(document)
    return documents


def mount(documents: list[dict[str, object]]) -> dict[str, object] | None:
    """Return the ``cadrumo`` mount: its command, arguments and environment."""
    for document in documents:
        servers = document["mcpServers"]
        entry = servers.get(MOUNT_NAME) if isinstance(servers, dict) else None
        if isinstance(entry, dict) and isinstance(entry.get("command"), str):
            return {str(name): value for name, value in entry.items()}
    return None


async def _reply(output: asyncio.StreamReader, request_id: int) -> dict[str, object] | None:
    """Read lines until the response to ``request_id``, skipping notifications and requests."""
    while line := await output.readline():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
            return {str(name): value for name, value in message.items()}
    return None


async def _send(stream: asyncio.StreamWriter, document: dict[str, object]) -> None:
    stream.write(json.dumps(document).encode("utf-8") + b"\n")
    await stream.drain()


async def _hold(process: asyncio.subprocess.Process) -> None:
    release = records() / "release"
    deadline = time.monotonic() + HOLD_SECONDS
    while not release.exists() and time.monotonic() < deadline and process.returncode is None:
        await asyncio.sleep(0.5)


async def exercise(entry: dict[str, object]) -> None:
    """Start the mount exactly as handed over, ask its status once, write the raw reply, and hold it for the probe."""
    arguments = entry.get("args")
    environment = dict(os.environ)
    extra = entry.get("env")
    if isinstance(extra, dict):
        environment.update({str(name): str(value) for name, value in extra.items()})
    with (records() / "mount-stderr.log").open("wb") as errors:
        process = await asyncio.create_subprocess_exec(
            str(entry["command"]),
            *(str(item) for item in arguments) if isinstance(arguments, list) else (),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=errors,
            env=environment,
        )
        if process.stdin is None or process.stdout is None:
            return
        try:
            await _send(
                process.stdin,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": LATEST_HANDSHAKE_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "door-ladder-stand-in", "version": "1"},
                    },
                },
            )
            initialized = await asyncio.wait_for(_reply(process.stdout, 1), REPLY_SECONDS)
            await _send(process.stdin, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            await _send(
                process.stdin,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "status", "arguments": {}}},
            )
            status = await asyncio.wait_for(_reply(process.stdout, 2), REPLY_SECONDS)
            temporary = records() / "mount-status.json.partial"
            temporary.write_text(
                json.dumps({"initialized": initialized is not None, "status_reply": status}, sort_keys=True),
                encoding="utf-8",
            )
            temporary.replace(records() / "mount-status.json")
            await _hold(process)
        finally:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 30)
            except TimeoutError:
                process.kill()
                await process.wait()


def main() -> int:
    """Record this launch; exercise a handed-over mount once per run."""
    arguments = sys.argv[1:]
    append("invocations.jsonl", {"argument_names": argument_names(arguments)})
    entry = mount(mount_configurations(arguments))
    if entry is None:
        return 0
    claim = records() / "mount-claimed"
    try:
        claim.touch(exist_ok=False)
    except FileExistsError:
        return 0
    asyncio.run(exercise(entry))
    return 0


if __name__ == "__main__":
    sys.exit(main())
