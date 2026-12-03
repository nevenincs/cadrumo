"""The installed module entry starts an empty-profile self-test and settles the shared authority."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from cadrumo.core.log_file_handler import AnnouncingRotatingFileHandler
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.authority_store import AuthorityStoreError
from cadrumo.domain.calculations.registry.tests.shared_authority_isolation import isolated_shared_authority
from cadrumo.tests.audited_process import run_audited_process
from cadrumo.tests.hang_guard import PROCESS_HANG_GUARD_SECONDS

from ....frontend.tui.launcher import main, run_module

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


@pytest.mark.hex_entrypoint
def test_module_entry_composes_the_production_session_rather_than_refusing(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Bare execution composes the installed session; it no longer fails closed.

    The refusal this once asserted was the gap, not the contract: the module
    is how ``aeat app tui`` starts, so an entry that printed
    ``workbench.root.composition_required`` and exited meant the product had
    no reachable workbench at all. What remains fail-closed is narrower and
    still proven here: against an empty profile store the self-test completes
    without inventing a profile to serve.
    """
    from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root

    with isolated_profile_storage_root(tmp_path=tmp_path):
        assert run_module(["--self-test"]) == 0

    assert "workbench.root.composition_required" not in capsys.readouterr().err


def test_an_orderly_exit_releases_the_shared_registry_authority(tmp_path: Path) -> None:
    """The shared owner holds its database open; the host lets go of it once the session ends in order."""
    from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root

    authority_root = tmp_path / "authority"
    authority_root.mkdir()
    with isolated_shared_authority(authority_root) as database:
        opened = bundled_indexed_authority()
        with opened.operation():
            pass

        with isolated_profile_storage_root(tmp_path=tmp_path / "profiles"):
            assert run_module(["--self-test"]) == 0

        with pytest.raises(AuthorityStoreError, match="closed"), opened.operation():
            pass
        # Windows refuses to delete a file a live connection holds.
        database.unlink()


def test_a_session_that_fails_leaves_the_shared_registry_authority_to_its_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A failure that escapes the session reaches the caller untouched and releases nothing."""
    from ....frontend.tui import installed_session

    def failing_session(*, headless: bool, auto_pilot: object) -> int:
        raise RuntimeError("session unavailable")

    monkeypatch.setattr(installed_session, "run_installed_workbench_session", failing_session)
    with isolated_shared_authority(tmp_path):
        opened = bundled_indexed_authority()
        with pytest.raises(RuntimeError, match="session unavailable"):
            main(headless=True)

        with opened.operation() as operation:
            assert operation.pin().logical_generation


# The session is replaced by one that logs an error while it would own the
# screen; the launcher's own logging set-up is what runs for real.
_TERMINAL_PROBE = """
import json, logging, sys
from cadrumo.core import logging as project_logging
from cadrumo.tests.hang_guard import HANG_GUARD_SECONDS as HANG
from cadrumo_runtime.host.frontend.tui import installed_session, launcher

sinks = []

def session(*, headless, auto_pilot):
    project_logging.get_logger("cadrumo.tests.tui_screen").error("record while the screen is drawn")
    assert project_logging.flush_logging(timeout=HANG), project_logging.diagnostic_delivery_status()
    sinks.extend(
        type(handler.sink).__name__
        for handler in logging.getLogger().handlers
        if isinstance(handler, project_logging.AsyncDiagnosticHandler)
    )
    return 0

installed_session.run_installed_workbench_session = session
status = launcher.main(headless=True)
assert project_logging.flush_logging(timeout=HANG), project_logging.diagnostic_delivery_status()
print(json.dumps({"status": status, "sinks": sinks}))
"""


def test_the_full_screen_session_logs_to_the_file_and_never_to_the_terminal(tmp_path: Path) -> None:
    """An error while the session draws the terminal reaches the log file, and nothing writes it over the screen."""
    storage_root = tmp_path / "root"
    log_file = storage_root / storage_location(StorageCategory.LOGS).relative_path() / "cadrumo.log"
    completed = run_audited_process(
        [sys.executable, "-c", _TERMINAL_PROBE],
        env={**os.environ, "CADRUMO_STORAGE_ROOT": str(storage_root), "CADRUMO_LOG_STDERR_LEVEL": "DEBUG"},
        capture_output=True,
        text=True,
        check=False,
        timeout=PROCESS_HANG_GUARD_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(str(completed.stdout))
    assert report == {"status": 0, "sinks": [AnnouncingRotatingFileHandler.__name__]}
    assert "record while the screen is drawn" not in str(completed.stderr)
    assert "record while the screen is drawn" in log_file.read_text(encoding="utf-8")
