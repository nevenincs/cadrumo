"""Pure command-metadata selection of documentation authentication input."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Unpack

import click
import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from cadrumo.core.config import override_settings
from cadrumo.tests.cli_fixture_ports import ClickInvokeKwargs
from cadrumo_runtime.commands.tests.config import runtime_cli

from .. import runner as sequence_runner
from ..schema import CommandProgram

pytestmark = [pytest.mark.unit, pytest.mark.hex_core, pytest.mark.docs]


@pytest.mark.parametrize(
    ("program", "args", "proof_field"),
    [
        (CommandProgram.AEAT, ("--format", "json", "app", "runtime", "status"), None),
        (CommandProgram.AEAT, ("app", "runtime", "start"), None),
        (CommandProgram.AEAT, ("--format=json", "config", "profile", "view"), "profile_passphrase"),
        (
            CommandProgram.AEAT,
            ("--profile", "docs-sequence-sandbox", "config", "profile", "view"),
            "profile_passphrase",
        ),
        (CommandProgram.AEAT, ("config", "profile", "view", "--help"), None),
        (CommandProgram.AEAT, ("not-a-command",), None),
        (CommandProgram.AEAT, ("--profile-secrets-stdin", "config", "profile", "view"), None),
        (CommandProgram.AEAT, ("--profile-auth-method", "password", "config", "profile", "view"), None),
        (CommandProgram.AEAT, ("--profile-secrets-fd=9", "config", "profile", "view"), None),
        (CommandProgram.AUTHENTICATION, ("config", "profile", "resume", "--secrets-stdin"), None),
        (CommandProgram.AEAT, ("config", "login", "docs-sequence-replacement"), "passphrase"),
        (CommandProgram.AEAT, ("config", "login", "missing-profile"), "passphrase"),
        (CommandProgram.AEAT, ("config", "login", "--help"), None),
        (CommandProgram.AEAT, ("config", "login", "docs-sequence-replacement", "--secrets-stdin"), None),
        (CommandProgram.AEAT, ("config", "login", "docs-sequence-replacement", "--secrets-fd=9"), None),
    ],
)
def test_frame_authentication_uses_real_command_metadata_and_preserves_authored_channels(
    monkeypatch: pytest.MonkeyPatch, program: CommandProgram, args: tuple[str, ...], proof_field: str | None
) -> None:
    """Only a declared private invocation receives the fixture-owned proof."""
    calls: list[tuple[tuple[str, ...], str | bytes | None]] = []

    def invoke(arguments: Sequence[str], **kwargs: Unpack[ClickInvokeKwargs]) -> Result:
        calls.append((tuple(arguments), kwargs.get("input")))
        return CliRunner().invoke(click.Command("invocation-port"))

    if program is CommandProgram.AUTHENTICATION:
        monkeypatch.setattr(runtime_cli, "invoke_runtime_cli", invoke)
    else:
        monkeypatch.setattr(sequence_runner, "invoke_cached_cli", invoke)
    with override_settings(cadrumo_dev_test_database_password=SecretStr("docs-frame-proof")):
        sequence_runner.invoke_authenticated_frame(args, program=program)
    assert len(calls) == 1
    actual_args, supplied = calls[0]
    if proof_field is not None:
        expected_args = (
            (*args, "--secrets-stdin") if proof_field == "passphrase" else ("--profile-secrets-stdin", *args)
        )
        assert actual_args == expected_args
        assert supplied is not None
        assert json.loads(supplied) == {proof_field: "docs-frame-proof"}
    else:
        assert actual_args == args
        assert supplied is None


def test_an_authored_stdin_payload_and_the_proof_each_reach_the_command_on_their_own_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``@stdin`` frame on a private command carries its payload and the profile proof on separate pipes.

    The product refuses two inputs it cannot verify as distinct, and in-process
    standard input has no descriptor to compare, so neither may ride it.
    """
    calls: list[tuple[tuple[str, ...], str | bytes | None, bytes, bytes]] = []

    def drain(arguments: Sequence[str], option: str) -> bytes:
        descriptor = int(arguments[arguments.index(option) + 1])
        content = os.read(descriptor, 4096)
        os.close(descriptor)
        return content

    def invoke(arguments: Sequence[str], **kwargs: Unpack[ClickInvokeKwargs]) -> Result:
        proof, payload = drain(arguments, "--profile-secrets-fd"), drain(arguments, "--secrets-fd")
        calls.append((tuple(arguments), kwargs.get("input"), proof, payload))
        return CliRunner().invoke(click.Command("invocation-port"))

    monkeypatch.setattr(sequence_runner, "invoke_cached_cli", invoke)
    command = ("--format", "json", "app", "ledger", "account", "add", "Synthetic", "--holding", "titular")
    account_material = '{"iban":"ES5500000000000000000001"}'
    with override_settings(cadrumo_dev_test_database_password=SecretStr("docs-frame-proof")):
        sequence_runner.invoke_authenticated_frame(
            (*command, "--secrets-stdin"), program=CommandProgram.AEAT, stdin=account_material
        )

    ((actual_args, supplied, proof, payload),) = calls
    assert actual_args[0] == "--profile-secrets-fd"
    assert actual_args[2:-2] == command
    assert actual_args[-2] == "--secrets-fd"
    assert supplied is None
    assert json.loads(proof) == {"profile_passphrase": "docs-frame-proof"}
    assert payload.decode() == account_material


def test_an_authored_stdin_payload_on_a_public_command_receives_no_proof(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[str, ...], str | bytes | None]] = []

    def invoke(arguments: Sequence[str], **kwargs: Unpack[ClickInvokeKwargs]) -> Result:
        calls.append((tuple(arguments), kwargs.get("input")))
        return CliRunner().invoke(click.Command("invocation-port"))

    monkeypatch.setattr(sequence_runner, "invoke_cached_cli", invoke)
    args = ("config", "login", "docs-sequence-replacement", "--secrets-stdin")
    sequence_runner.invoke_authenticated_frame(args, program=CommandProgram.AEAT, stdin='{"passphrase":"authored"}')

    assert calls == [(args, '{"passphrase":"authored"}')]
