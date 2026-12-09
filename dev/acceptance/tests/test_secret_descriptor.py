"""A command's document on stdin and the profile passphrase on its own inherited descriptor reach a real child."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ..installed_cli import InstalledCli
from ..secret_descriptor import run_with_secret_descriptor

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

#: The child runs the CLI's own channel preflight and descriptor reader, then
#: answers with an envelope naming the passphrase's digest, never its text.
_PRODUCT_READER = """
import hashlib, json, sys
from cadrumo.entrypoints.cli.profile_authentication_gate import preflight_sources
from cadrumo_client.commands.profile_authentication import ProfileAuthenticationSecrets
from cadrumo_client.commands.secure_input import (
    MachineSecretChannel, MachineSecretSelection, ProfileSecretChannel, ProfileSecretSelection,
    read_profile_secret_payload,
)
arguments = sys.argv[1:]
descriptor = int(arguments[arguments.index("--profile-secrets-fd") + 1])
root = ProfileSecretSelection(channel=ProfileSecretChannel.FILE_DESCRIPTOR, descriptor=descriptor)
preflight_sources(root=root, leaf=MachineSecretSelection(channel=MachineSecretChannel.STDIN))
passphrase = read_profile_secret_payload(ProfileAuthenticationSecrets, selection=root).profile_passphrase
document = json.loads(sys.stdin.buffer.read())
print(json.dumps({"schema_version": "2", "status": "success", "result": {
    "arguments": arguments,
    "passphrase_sha256": hashlib.sha256(passphrase.get_secret_value().encode()).hexdigest(),
    "document": document,
}}))
"""


def test_an_authenticated_command_with_a_document_sends_the_passphrase_on_its_own_descriptor(tmp_path: Path) -> None:
    passphrase = f"{tmp_path.name}-synthetic-profile-passphrase"
    document = {"revision": {"asset_kind": "synthetic"}, "descriptor": {"name": "Synthetic element"}}
    cli = InstalledCli(
        Path(sys.executable),
        storage_root=tmp_path,
        authority_root=tmp_path,
        passphrase=passphrase,
        cli_argument_prefix=("-c", _PRODUCT_READER),
    )

    answer = cli.run(
        ("app", "ledger", "actividad-asset", "create", "--asset-stdin"), stdin_payload=json.dumps(document)
    )

    result = answer["result"]
    arguments = result["arguments"]
    assert arguments[:3] == ["--format", "json", "--profile-secrets-fd"]
    assert arguments[4:] == ["app", "ledger", "actividad-asset", "create", "--asset-stdin"]
    assert "--profile-secrets-stdin" not in arguments
    assert result["passphrase_sha256"] == hashlib.sha256(passphrase.encode()).hexdigest()
    assert result["document"] == document
    assert passphrase not in json.dumps(answer)
    assert [(command.returncode, command.status) for command in cli.commands] == [(0, "success")]


@pytest.mark.parametrize("unread_input_bytes", [0, 1024**2], ids=["no-input", "input-larger-than-the-pipe"])
def test_a_child_that_outlives_its_timeout_is_stopped_and_reported(tmp_path: Path, unread_input_bytes: int) -> None:
    """A child that never reads stdin cannot hold the run past its timeout, however large the document."""
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_secret_descriptor(
            lambda descriptor: [sys.executable, "-c", "import time; time.sleep(120)", str(descriptor)],
            secret=b"{}",
            input_text="x" * unread_input_bytes,
            cwd=tmp_path,
            env=dict(os.environ),
            timeout=3,
        )
    assert time.monotonic() - started < 60
