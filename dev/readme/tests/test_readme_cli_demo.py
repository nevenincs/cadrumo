"""Real bootstrap and identity checks for the generated README CLI demo."""

from __future__ import annotations

import sys

import pytest

from dev.packaging.command_execution import run_command
from dev.paths import REPO_ROOT

from .. import prepare_cli_demo, render_cli_demo

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def test_demo_authorities_use_only_cadrumo_product_paths_and_commands() -> None:
    """The renderer and preparer contain no retired product bootstrap or command."""
    assert prepare_cli_demo.CLI_BOOTSTRAP == "from cadrumo_runtime.host.frontend.cli.bootstrap import main; main()"
    assert render_cli_demo.CLI_BOOTSTRAP == prepare_cli_demo.CLI_BOOTSTRAP
    shown = render_cli_demo.display_command()
    ran = "aeat " + " ".join(render_cli_demo.cli_arguments())
    assert shown.startswith("aeat app quickfile ")
    assert ran == shown, (
        "the README shows display_command() but the demo runs cli_arguments(); a prefix check "
        "cannot tell the two apart, so a reader would be given an invocation that was never "
        f"the one demonstrated: shown {shown!r}, ran {ran!r}"
    )
    assert prepare_cli_demo.DEMO_ROOT == REPO_ROOT / "var" / "readme-demo"


def test_demo_bootstrap_runs_the_real_cadrumo_help_surface() -> None:
    """The exact subprocess bootstrap used by the demo reaches the live Cadrumo CLI."""
    completed = run_command(
        [sys.executable, "-c", prepare_cli_demo.CLI_BOOTSTRAP, "--help"],
        cwd=REPO_ROOT,
        environment=prepare_cli_demo.demo_environment(),
        errors="replace",
        timeout_seconds=None,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines()[0] == ("CADRUMO - local-first workflow with the Spanish Tax Agency (AEAT)")
    assert "import aeat" not in completed.stderr
