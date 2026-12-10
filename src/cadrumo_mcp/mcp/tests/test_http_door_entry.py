"""The installed ``cadrumo-mcp --http`` entry binds as asked, reports its typed bind state, and refuses unkeyed work."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import sysconfig
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_ANSWER_SECONDS = 60
_BIND_FAILED_EXIT = 4
_USAGE_EXIT = 2


def _executable() -> Path:
    executable = Path(sysconfig.get_path("scripts")) / ("cadrumo-mcp.exe" if sys.platform == "win32" else "cadrumo-mcp")
    assert executable.is_file(), "the installed MCP entry point is required"
    return executable


def _environment(tmp_path: Path) -> dict[str, str]:
    return {
        **os.environ,
        "CADRUMO_STORAGE_ROOT": str(tmp_path / "storage"),
        "PYDANTIC_DISABLE_PLUGINS": "__all__",
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@asynccontextmanager
async def _entry(tmp_path: Path, *arguments: str) -> AsyncGenerator[asyncio.subprocess.Process]:
    process = await asyncio.create_subprocess_exec(
        _executable(),
        *arguments,
        cwd=tmp_path,
        env=_environment(tmp_path),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
        await asyncio.wait_for(process.communicate(), _ANSWER_SECONDS)


async def _first_state(process: asyncio.subprocess.Process) -> dict[str, object]:
    assert process.stdout is not None
    line = await asyncio.wait_for(process.stdout.readline(), _ANSWER_SECONDS)
    assert line, "the door reports its bind state before anything else"
    state = json.loads(line)
    assert isinstance(state, dict)
    return {str(name): value for name, value in state.items()}


def test_the_entry_listens_as_bound_and_refuses_every_request_unread(tmp_path: Path) -> None:
    async def scenario() -> None:
        port = _free_port()
        async with _entry(tmp_path, "--http", "--port", str(port), "--bind", "this-computer") as process:
            assert await _first_state(process) == {
                "state": "listening",
                "port": port,
                "listening": ["127.0.0.1", "::1"],
                "cause": None,
            }
            async with httpx.AsyncClient(trust_env=False, timeout=_ANSWER_SECONDS) as client:
                for host in ("127.0.0.1", "[::1]"):
                    response = await client.post(f"http://{host}:{port}/mcp", json={})
                    assert response.status_code == 401
                    assert response.headers["www-authenticate"] == "Bearer"
                    assert response.content == b""

    asyncio.run(scenario())


def test_a_held_port_ends_the_entry_with_port_in_use(tmp_path: Path) -> None:
    async def scenario() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            port = int(holder.getsockname()[1])
            async with _entry(tmp_path, "--http", "--port", str(port), "--bind", "this-computer") as process:
                state = await _first_state(process)
                assert await asyncio.wait_for(process.wait(), _ANSWER_SECONDS) == _BIND_FAILED_EXIT
        assert state["state"] == "port_in_use"
        assert state["listening"] == []
        assert isinstance(state["cause"], str)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "arguments",
    [
        ("--http",),
        ("--http", "--port", "80"),
        ("--http", "--port", "23000", "--bind", "nowhere"),
        ("--http", "--port", "23000", "--profile-id", "00000000-0000-4000-8000-000000000000"),
        ("--port", "23000"),
        ("--bind", "this-computer"),
    ],
)
def test_an_incomplete_or_mixed_door_command_is_refused(tmp_path: Path, arguments: tuple[str, ...]) -> None:
    async def scenario() -> None:
        async with _entry(tmp_path, *arguments) as process:
            assert await asyncio.wait_for(process.wait(), _ANSWER_SECONDS) == _USAGE_EXIT
            assert process.stdout is not None
            assert await process.stdout.read() == b""

    asyncio.run(scenario())
