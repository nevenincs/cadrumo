"""The installed ``cadrumo-mcp --http`` entry is the desktop's child: it lives exactly as long as its starter pipe."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import sysconfig
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.hex_core]

_ANSWER_SECONDS = 60
_HELD_SECONDS = 2
_SECRET_BYTES = 32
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


@asynccontextmanager
async def _entry(
    tmp_path: Path, *arguments: str, stdin: int = asyncio.subprocess.DEVNULL
) -> AsyncGenerator[asyncio.subprocess.Process]:
    process = await asyncio.create_subprocess_exec(
        _executable(),
        *arguments,
        cwd=tmp_path,
        env=_environment(tmp_path),
        stdin=stdin,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
        await asyncio.wait_for(process.communicate(), _ANSWER_SECONDS)


def test_a_door_started_without_a_pipe_exits_at_once(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _entry(tmp_path, "--http", "--starter-pipe") as process:
            assert await asyncio.wait_for(process.wait(), _ANSWER_SECONDS) == 0
            assert process.stdout is not None
            assert await process.stdout.read() == b""

    asyncio.run(scenario())


def test_the_door_lives_while_its_pipe_is_open_and_exits_when_it_closes(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with _entry(tmp_path, "--http", "--starter-pipe", stdin=asyncio.subprocess.PIPE) as process:
            assert process.stdin is not None
            # A whole secret with no runtime to admit it: the door keeps presenting it until the pipe closes.
            process.stdin.write(b"\x01" * _SECRET_BYTES)
            await process.stdin.drain()
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(process.wait()), _HELD_SECONDS)
            process.stdin.close()
            # The door leaves its loop only at the pipe's end, so exiting at all shows the close ended it. The
            # bound covers the interpreter's start-up, which a loaded machine can stretch past the close; that
            # an abort ends the retries before the window does is shown in-process, without start-up.
            assert await asyncio.wait_for(process.wait(), _ANSWER_SECONDS) == 0
            assert process.stdout is not None
            states = [json.loads(line) for line in (await process.stdout.read()).splitlines()]
            assert states == [{"admission": "unregistered"}]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "arguments",
    [
        ("--http",),
        ("--starter-pipe",),
        ("--http", "--starter-pipe", "--port", "23000"),
        ("--http", "--starter-pipe", "--profile-id", "00000000-0000-4000-8000-000000000000"),
    ],
)
def test_an_incomplete_or_mixed_door_command_is_refused(tmp_path: Path, arguments: tuple[str, ...]) -> None:
    async def scenario() -> None:
        async with _entry(tmp_path, *arguments) as process:
            assert await asyncio.wait_for(process.wait(), _ANSWER_SECONDS) == _USAGE_EXIT
            assert process.stdout is not None
            assert await process.stdout.read() == b""

    asyncio.run(scenario())
