"""Credential set keeps the password off argv and output and correlates its settled receipt."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
import typer
from pydantic import BaseModel

from cadrumo.application.auth.credential_operations import (
    AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
    AuthCredentialSaveRequest,
    AuthCredentialSaveResult,
)
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.payloads import AuthCredentialSetPayload
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.contracts.contracts import RefusalCode

from ... import auth as auth_cli
from ... import runtime_auth_credential as bridge

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("7cc00000-0000-4000-8000-0000000000cc")
_OPERATION_ID = "c" * 64
_SYNTHETIC_TEXT = "synthetic-sign-in-text"


def _context() -> typer.Context:
    return cast(typer.Context, cast(object, None))


def _bind(
    monkeypatch: pytest.MonkeyPatch,
    projection: BaseModel,
    *,
    effect: OperationEffect = OperationEffect.UPDATED,
    terminal_condition: OperationTerminalCondition = OperationTerminalCondition.SUCCEEDED,
) -> list[tuple[BaseModel, dict[str, object], bytes]]:
    client = SimpleNamespace(profile_id=_PROFILE)
    submitted: list[tuple[BaseModel, dict[str, object], bytes]] = []
    monkeypatch.setattr(bridge, "resolve_active_profile_pointer", lambda: SimpleNamespace(bucket_id=_PROFILE))
    monkeypatch.setattr(bridge, "require_profile_client", lambda _ctx, *, expected_profile_id: client)

    def submit(_client: object, request: BaseModel, **options: object) -> RegisteredOperationCompletion[BaseModel]:
        secret = options["secret"]
        assert isinstance(secret, bytearray)
        submitted.append((request, options, bytes(secret)))
        return RegisteredOperationCompletion(
            operation_id=_OPERATION_ID, projection=projection, effect=effect, terminal_condition=terminal_condition
        )

    monkeypatch.setattr(bridge, "run_registered_operation", submit)
    return submitted


def test_save_sends_one_protected_json_frame_and_wipes_every_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    submitted = _bind(monkeypatch, AuthCredentialSaveResult(provider="clave_permanente"))
    password = bytearray(_SYNTHETIC_TEXT.encode("utf-8"))

    result = bridge.run_auth_credential_save(_context(), provider="clave_permanente", password=password)

    assert result == AuthCredentialSaveResult(provider="clave_permanente")
    ((request, options, frame),) = submitted
    assert request == AuthCredentialSaveRequest(provider="clave_permanente")
    assert _SYNTHETIC_TEXT not in request.model_dump_json()
    assert json.loads(frame) == {"password": _SYNTHETIC_TEXT}
    assert options["definition_id"] == AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID
    assert options["subject_ref"] == profile_operation_subject(str(_PROFILE))
    assert password == bytes(len(password))


def test_a_quote_or_backslash_in_the_password_stays_one_json_string(monkeypatch: pytest.MonkeyPatch) -> None:
    submitted = _bind(monkeypatch, AuthCredentialSaveResult(provider="certificate"))
    tricky = 'a"b\\c}{"password":"other"'

    bridge.run_auth_credential_save(_context(), provider="certificate", password=bytearray(tricky.encode("utf-8")))

    assert json.loads(submitted[0][2]) == {"password": tricky}


@pytest.mark.parametrize(
    ("projection", "effect", "terminal_condition"),
    [
        (
            AuthCredentialSaveResult(provider="certificate"),
            OperationEffect.UPDATED,
            OperationTerminalCondition.SUCCEEDED,
        ),
        (
            AuthCredentialSaveResult(provider="clave_permanente", saved=False),
            OperationEffect.UPDATED,
            OperationTerminalCondition.SUCCEEDED,
        ),
        (
            AuthCredentialSaveResult(provider="clave_permanente"),
            OperationEffect.NONE,
            OperationTerminalCondition.SUCCEEDED,
        ),
        (
            AuthCredentialSaveResult(provider="clave_permanente"),
            OperationEffect.UNKNOWN,
            OperationTerminalCondition.SUCCEEDED,
        ),
        (
            AuthCredentialSaveResult(provider="clave_permanente"),
            OperationEffect.UPDATED,
            OperationTerminalCondition.FAILED,
        ),
    ],
    ids=["other-provider", "not-saved", "no-effect", "unknown-effect", "failed-terminal"],
)
def test_save_refuses_a_receipt_that_does_not_correlate(
    monkeypatch: pytest.MonkeyPatch,
    projection: AuthCredentialSaveResult,
    effect: OperationEffect,
    terminal_condition: OperationTerminalCondition,
) -> None:
    _bind(monkeypatch, projection, effect=effect, terminal_condition=terminal_condition)
    password = bytearray(_SYNTHETIC_TEXT.encode("utf-8"))

    with pytest.raises(CliRefusedBoundaryError) as error:
        bridge.run_auth_credential_save(_context(), provider="clave_permanente", password=password)

    assert error.value.context is not None
    assert error.value.context["operation_id"] == _OPERATION_ID
    assert error.value.context["reason"] == RefusalCode.INVALID_FRAME.value
    assert password == bytes(len(password))


def test_no_active_profile_refuses_before_runtime_and_still_wipes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "resolve_active_profile_pointer", lambda: None)
    monkeypatch.setattr(
        bridge,
        "require_profile_client",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("no profile means no worker")),
    )
    password = bytearray(_SYNTHETIC_TEXT.encode("utf-8"))

    with pytest.raises(CliRefusedBoundaryError) as error:
        bridge.run_auth_credential_save(_context(), provider="certificate", password=password)

    assert error.value.translated_message == "cli.config.auth.no_active_bucket"
    assert password == bytes(len(password))


@pytest.mark.parametrize("provider", ["clave_movil", "Clave_Permanente", "private-provider-input"])
def test_a_provider_without_a_stored_password_refuses_without_echo(provider: str) -> None:
    with pytest.raises(CliRefusedBoundaryError) as error:
        bridge.credential_provider(provider)

    assert error.value.translated_message == "errors.refused.refused_cli_validation_boundary"
    assert error.value.context == {"field": "provider", "choices": ("certificate", "clave_permanente")}
    assert provider not in repr(error.value.context)


def test_the_handler_reads_stdin_strictly_and_emits_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real channel selection and strict reader feed the bridge; the envelope carries no secret."""
    received: list[tuple[str, bytes]] = []
    emitted: list[dict[str, object]] = []

    def save(_ctx: object, *, provider: str, password: bytearray) -> AuthCredentialSaveResult:
        received.append((provider, bytes(password)))
        password[:] = bytes(len(password))
        return AuthCredentialSaveResult(provider="certificate")

    monkeypatch.setattr(auth_cli, "activate_subcommand_output_language", lambda *_args: None)
    monkeypatch.setattr("cadrumo_runtime.commands.runtime_auth_credential.run_auth_credential_save", save)
    monkeypatch.setattr(auth_cli, "emit_envelope", lambda _ctx, **kwargs: emitted.append(kwargs))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps({"password": _SYNTHETIC_TEXT}).encode())))

    auth_cli.auth_credential_set(_context(), provider="certificate", secrets_stdin=True)

    assert received == [("certificate", _SYNTHETIC_TEXT.encode("utf-8"))]
    ((envelope,),) = (emitted,)
    assert envelope["command"] == "config.auth.credential.set"
    assert envelope["result"] == AuthCredentialSetPayload(provider="certificate", saved=True)
    assert envelope["lines"] == ("provider\tcertificate", "saved\tTrue")
    assert _SYNTHETIC_TEXT not in repr(envelope)


def test_the_handler_refuses_both_channels_before_reading_either(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_cli, "activate_subcommand_output_language", lambda *_args: None)
    monkeypatch.setattr(
        "cadrumo_runtime.commands.runtime_auth_credential.run_auth_credential_save",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("a conflict must not submit")),
    )

    with pytest.raises(CliRefusedBoundaryError) as error:
        auth_cli.auth_credential_set(_context(), provider="certificate", secrets_stdin=True, secrets_fd=5)

    assert error.value.translated_message == "cli.config.custody.errors.secrets_channel_conflict"


def test_the_handler_refuses_a_non_password_provider_before_reading_the_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unread() -> object:
        raise AssertionError("the channel must not be read for a refused provider")

    monkeypatch.setattr(auth_cli, "activate_subcommand_output_language", lambda *_args: None)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=SimpleNamespace(read=unread), read=unread))

    with pytest.raises(CliRefusedBoundaryError) as error:
        auth_cli.auth_credential_set(_context(), provider="clave_movil", secrets_stdin=True)

    assert error.value.translated_message == "errors.refused.refused_cli_validation_boundary"
