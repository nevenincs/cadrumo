"""A JSON command's parsed result is its stdout, whatever reaches stderr meanwhile."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import override

import pytest

from cadrumo.tests.cli_fixture_ports import CliInvocation

from ...native_commands.runtime_profile_cli_fixture import native_cli_profile_scope

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_DIAGNOSTIC = "portable worker diagnostic CancelledError [('portable_human_cli_runtime.py', 419, 'run')]"


class _DiagnosticOnFirstRecord(logging.Handler):
    """Write a profile worker's teardown diagnostic to stderr when the command first logs.

    The handler runs while the command is executing, so the write lands on the
    stderr the runner has bound for that invocation, as a profile worker
    thread's teardown diagnostic does when it fires while a command runs.
    """

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.written = False

    @override
    def emit(self, record: logging.LogRecord) -> None:
        if not self.written:
            self.written = True
            print(_DIAGNOSTIC, file=sys.stderr)


@contextmanager
def _diagnostic_during_logging() -> Generator[_DiagnosticOnFirstRecord]:
    handler = _DiagnosticOnFirstRecord()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield handler
    finally:
        root.removeHandler(handler)


def test_a_stderr_diagnostic_during_a_json_command_stays_out_of_its_parsed_result(
    tmp_path: Path, run_cadrumo_cli: CliInvocation
) -> None:
    with native_cli_profile_scope(tmp_path / "native") as profile:
        profile.register(label="json-channel", facts={})
        assert profile.label is not None
        with _diagnostic_during_logging() as diagnostic:
            result = run_cadrumo_cli(
                [
                    "--language",
                    "en",
                    "--profile",
                    profile.label,
                    "--profile-secrets-stdin",
                    "--format",
                    "json",
                    "app",
                    "ledger",
                    "list",
                ],
                input=json.dumps({"profile_passphrase": profile.passphrase}),
            )

    assert diagnostic.written
    assert _DIAGNOSTIC in result.stderr
    assert _DIAGNOSTIC not in result.output
    assert result.exit_code == 0, result.stderr
    assert json.loads(result.output)["result"]["items"] == []


def test_a_text_command_keeps_stderr_in_its_terminal_view(run_cadrumo_cli: CliInvocation) -> None:
    result = run_cadrumo_cli(["--language", "en", "app", "no-such-verb"])

    assert result.exit_code != 0
    assert result.stderr
    assert result.stderr.strip() in result.output
