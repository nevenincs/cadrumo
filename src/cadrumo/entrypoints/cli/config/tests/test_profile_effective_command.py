"""The effective fact command reserves its protected input before authentication."""

from __future__ import annotations

import pytest

from ...tests.cli_runner import invoke_cached_cli

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_effective_fact_command_has_one_protected_input() -> None:
    command = ["config", "profile", "set-effective"]
    help_result = invoke_cached_cli(["--language", "en", *command, "--help"])
    missing = invoke_cached_cli(["--language", "en", *command])
    collision = invoke_cached_cli(["--language", "en", "--profile-secrets-stdin", *command, "--fact-stdin"])

    assert help_result.exit_code == 0
    assert "--fact-stdin" in help_result.output
    assert missing.exit_code != 0
    assert "Use --fact-stdin" in missing.output
    assert collision.exit_code != 0
    assert "Standard input cannot carry both" in collision.output
