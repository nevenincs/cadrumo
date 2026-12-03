"""The binding signal's detailed artifact stays inside the owning checkout by default.

A direct ``python -m dev.registry.bindings`` run once wrote its artifact beneath the
application storage root. Without an explicit destination it now writes a fresh folder
under the checkout's ``.tmp/``; under the just command it writes the run's artifact folder.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

from dev.paths import REPO_ROOT, TEMP_ROOT

from ..bindings import SIGNAL_FILE_NAME, default_signal_output, main

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_default_output_resolves_inside_the_worktree_scratch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CADRUMO_DEV_ARTIFACTS_DIR", raising=False)
    started = datetime(2001, 2, 3, 4, 5, 6).astimezone()

    first = default_signal_output(now=started)
    second = default_signal_output(now=started)

    assert first.name == SIGNAL_FILE_NAME
    assert first.is_relative_to(TEMP_ROOT)
    assert first.resolve().is_relative_to(REPO_ROOT.resolve())
    assert first.parent.parent.name == "2001-02-03-registry-bindings"
    assert first != second
    assert not first.parent.exists()


def test_run_artifact_directory_takes_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CADRUMO_DEV_ARTIFACTS_DIR", str(tmp_path / "artifacts"))

    assert default_signal_output() == tmp_path / "artifacts" / SIGNAL_FILE_NAME


def test_main_without_output_reports_the_run_artifact_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv("CADRUMO_DEV_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setattr(sys, "argv", ["bindings", "--root", str(tmp_path)])

    assert main() == 2
    envelope = json.loads(capsys.readouterr().out)

    assert envelope["output"] == (artifacts / SIGNAL_FILE_NAME).resolve().as_posix()
