"""The process-held published-authority lease ends cleanly when no session releases it."""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]


def _hold_the_lease_and_exit(stderr_path: str) -> None:
    """Take the process lease as a fixture producer does, then let the interpreter end."""
    from .published_authority_support import published_authority_operation

    descriptor = os.open(stderr_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(descriptor, 2)
    os.close(descriptor)
    published_authority_operation()


def test_a_lease_no_session_released_is_released_at_exit_in_its_own_context(tmp_path: Path) -> None:
    stderr_path = tmp_path / "stderr.txt"
    child = multiprocessing.get_context("spawn").Process(target=_hold_the_lease_and_exit, args=(str(stderr_path),))
    child.start()
    child.join(timeout=600)

    assert child.exitcode == 0
    written = stderr_path.read_text(encoding="utf-8", errors="replace")
    assert "created in a different Context" not in written, written
    assert "Exception ignored" not in written, written
