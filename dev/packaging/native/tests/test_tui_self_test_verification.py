"""The package's TUI smoke starts exactly what ``aeat app tui`` starts, headless."""

from __future__ import annotations

import pytest

from cadrumo.entrypoints.tui.module_arguments import headless_invocation
from cadrumo_runtime.host.frontend.cli.tui_launcher import TUI_ROOT_MODULE, tui_root_command

from ..platforms import windows_verify

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def test_the_smoke_runs_the_launched_module_in_its_self_test() -> None:
    arguments = windows_verify.tui_self_test_arguments()
    launched = tui_root_command("interpreter")[1:]
    assert arguments[: len(launched)] == launched
    assert arguments[1:3] == ["-m", TUI_ROOT_MODULE]
    assert headless_invocation(arguments[len(launched) :]) is True
