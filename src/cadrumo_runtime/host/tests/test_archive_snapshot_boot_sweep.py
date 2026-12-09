"""The runtime's boot removes a crashed export's plaintext snapshot, spares a running one, and boots despite a failure."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.storage.custody.archive_snapshot_scratch import archive_snapshot_directory
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from cadrumo.tests.process_support import fixture_environment, native_python
from cadrumo_client.contracts.contracts import ExitReason

from ..supervised_protocol import RuntimeStopping
from .test_supervised_runtime import (
    announcement,
    exit_code,
    log_text,
    send,
    supervised,
    supervised_runtime_endpoint,
    supervised_runtime_ready,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_SNAPSHOT_BYTES = b"synthetic decrypted profile pages"

#: A child that takes a snapshot directory the way an export does and dies inside it, leaving it behind.
_CRASHING_EXPORT = """
import os, sys
from pathlib import Path
from cadrumo.adapters.persistence.storage.custody.archive_snapshot_scratch import archive_snapshot_directory
with archive_snapshot_directory(Path(sys.argv[1])) as directory:
    (directory / "snapshot.sqlite").write_bytes(b"synthetic decrypted profile pages")
    print(directory.name, flush=True)
    os._exit(0)
"""


def _temporary_root(root: Path) -> Path:
    return root / storage_location(StorageCategory.TEMPORARY_FILES).relative_path()


async def _crash_left_snapshot(temporary_root: Path) -> Path:
    process = await asyncio.create_subprocess_exec(
        str(native_python()),
        "-c",
        _CRASHING_EXPORT,
        str(temporary_root),
        env=fixture_environment(),
        stdout=asyncio.subprocess.PIPE,
    )
    output, _ = await asyncio.wait_for(process.communicate(), timeout=120)
    assert process.returncode == 0
    left = temporary_root / output.decode("ascii").strip()
    assert (left / "snapshot.sqlite").read_bytes() == _SNAPSHOT_BYTES
    return left


async def _boot_and_stop(root: Path) -> None:
    endpoint = supervised_runtime_endpoint(root)
    async with supervised(root, endpoint.storage_identity) as process:
        await supervised_runtime_ready(process)
        await send(process, b'{"type":"session-end"}\n')
        assert await announcement(process) == RuntimeStopping(reason=ExitReason.SESSION_END_SETTLE)
        assert await exit_code(process) == ExitReason.SESSION_END_SETTLE


@pytest.mark.asyncio
async def test_boot_removes_a_crashed_exports_snapshot_and_spares_a_running_one(tmp_path: Path) -> None:
    temporary_root = _temporary_root(tmp_path)

    with archive_snapshot_directory(temporary_root) as running:
        (running / "snapshot.sqlite").write_bytes(_SNAPSHOT_BYTES)
        # Taken after the running export's own sweep, so only the boot can remove it.
        left = await _crash_left_snapshot(temporary_root)
        await _boot_and_stop(tmp_path)

        assert not left.exists()
        assert not left.with_name(left.name + ".held").exists()
        assert (running / "snapshot.sqlite").read_bytes() == _SNAPSHOT_BYTES

    logged = log_text(tmp_path)
    assert re.search(r"archive_snapshot_sweep \| \{[^\n]*\"item_count\":1\b", logged)
    assert left.name not in logged
    assert running.name not in logged


@pytest.mark.asyncio
async def test_a_sweep_that_fails_does_not_stop_boot(tmp_path: Path) -> None:
    # A file where the temporary directory belongs: the sweep refuses it, and the runtime boots anyway.
    temporary_root = _temporary_root(tmp_path)
    temporary_root.parent.mkdir(parents=True, exist_ok=True)
    temporary_root.write_bytes(b"not a directory")

    await _boot_and_stop(tmp_path)

    logged = log_text(tmp_path)
    assert re.search(r"archive_snapshot_sweep_skipped \| \{[^\n]*\"error_type\":\"\w+\"", logged)
    assert str(temporary_root) not in logged
