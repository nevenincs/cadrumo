"""The process-held published-authority leases end cleanly when no session releases them."""

from __future__ import annotations

import importlib
import multiprocessing
import os
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_HOLDERS = (
    ("cadrumo.adapters.persistence.profile.tests.published_authority_support", "published_authority_operation"),
    ("test_support.authority_operation", "pinned_operation_for_tests"),
)


def _hold_the_lease_and_exit(stderr_path: str, module: str, holder: str) -> None:
    """Take the process lease as a fixture producer does, then let the interpreter end."""
    descriptor = os.open(stderr_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(descriptor, 2)
    os.close(descriptor)
    getattr(importlib.import_module(module), holder)()


@pytest.mark.parametrize(("module", "holder"), _HOLDERS)
def test_a_lease_no_session_released_is_released_at_exit_in_its_own_context(
    tmp_path: Path, module: str, holder: str
) -> None:
    stderr_path = tmp_path / "stderr.txt"
    child = multiprocessing.get_context("spawn").Process(
        target=_hold_the_lease_and_exit, args=(str(stderr_path), module, holder)
    )
    child.start()
    child.join(timeout=600)

    assert child.exitcode == 0
    written = stderr_path.read_text(encoding="utf-8", errors="replace")
    assert "created in a different Context" not in written, written
    assert "Exception ignored" not in written, written
