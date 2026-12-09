"""A command's document on stdin and the profile passphrase on its own inherited descriptor reach a real child."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path

import pytest

from cadrumo.core.type_guards import is_str_keyed_dict
from cadrumo.tests.subprocess_cli import subprocess_cli_env

from ..installed_cli import InstalledCli
from ..secret_descriptor import run_with_secret_descriptor

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

#: A cold CLI start behind its launcher, on a busy host.
_LAUNCHER_TIMEOUT_SECONDS = 180
#: Far past the descriptors any launcher in the chain holds open.
_UNGIVEN_DESCRIPTOR_OFFSET = 40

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


#: Far past any OS pipe buffer, so a secret written before the child exists has no reader to drain it.
_LARGE_SECRET_BYTES = 4 * 1024**2
#: A child that reads its descriptor and exits does so in well under this.
_LARGE_SECRET_CHILD_TIMEOUT_SECONDS = 60
#: Past the child's own timeout, so only a launch that never returns outlasts it.
_LARGE_SECRET_BOUND_SECONDS = 90

_DESCRIPTOR_DIGEST = (
    "import hashlib, os, sys\n"
    "with os.fdopen(int(sys.argv[1]), 'rb') as secret:\n"
    "    print(len(data := secret.read()), hashlib.sha256(data).hexdigest())\n"
)


def test_a_secret_larger_than_the_pipe_buffer_reaches_the_child_whole(tmp_path: Path) -> None:
    """The secret is fed once the child exists, so its size cannot deadlock the launch."""
    secret = bytes(range(256)) * (_LARGE_SECRET_BYTES // 256)
    outcome: list[subprocess.CompletedProcess[str]] = []
    run = threading.Thread(
        target=lambda: outcome.append(
            run_with_secret_descriptor(
                lambda descriptor: [sys.executable, "-c", _DESCRIPTOR_DIGEST, str(descriptor)],
                secret=secret,
                input_text="",
                cwd=tmp_path,
                env=dict(os.environ),
                timeout=_LARGE_SECRET_CHILD_TIMEOUT_SECONDS,
            )
        ),
        daemon=True,
    )
    run.start()
    run.join(_LARGE_SECRET_BOUND_SECONDS)
    assert not run.is_alive(), "the launch did not return: the secret blocked with no reader"
    [completed] = outcome
    assert completed.returncode == 0, completed
    assert completed.stdout.split() == [str(len(secret)), hashlib.sha256(secret).hexdigest()]


def _console_script(name: str) -> Path:
    return Path(sysconfig.get_path("scripts")) / (f"{name}.exe" if sys.platform == "win32" else name)


def test_the_installed_console_script_hands_the_descriptor_to_the_cli_it_starts(tmp_path: Path) -> None:
    """The ``aeat`` console script is a launcher, not the interpreter; the descriptor must survive it.

    ``config profile create --secrets-fd`` reads its descriptor before anything
    else needs a runtime, so its refusal says whether the CLI behind the
    launcher read the secret or could not reach the descriptor at all. The
    secret is a well-formed object without the passphrase fields, so the command
    refuses either way and creates no profile.
    """
    executable = _console_script("aeat")
    assert executable.is_file(), executable
    environment = subprocess_cli_env(
        strip_prefixes=("AEAT_", "PYTEST_", "CADRUMO_"),
        extra={"CADRUMO_STORAGE_ROOT": str(tmp_path / "storage"), "CADRUMO_OUTPUT_LANGUAGE": "en"},
    )

    def refusal(descriptor_offset: int) -> dict[str, object]:
        completed = run_with_secret_descriptor(
            lambda descriptor: [
                str(executable),
                "--format",
                "json",
                "config",
                "profile",
                "create",
                "Synthetic launcher subject",
                "--secrets-fd",
                str(descriptor + descriptor_offset),
            ],
            secret=b"{}",
            input_text="",
            cwd=tmp_path,
            env=environment,
            timeout=_LAUNCHER_TIMEOUT_SECONDS,
        )
        assert completed.returncode == 2, completed
        error = json.loads(completed.stderr)["error"]
        assert error["code"] == "REFUSED_CLI_BOUNDARY", error
        context: object = error["context"]
        assert is_str_keyed_dict(context), error
        return context

    assert refusal(0) == {"expected_fields": "passphrase, passphrase_confirmation"}
    # The same launch naming a descriptor the child was not given: what a launcher that drops it would produce.
    assert set(refusal(_UNGIVEN_DESCRIPTOR_OFFSET)) == {"descriptor"}
