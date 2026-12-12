"""The credential set CLI stores a provider password through one native exact-profile worker."""

from __future__ import annotations

import json
import os
import threading
from contextlib import suppress
from pathlib import Path

import pytest
from pydantic import BaseModel

import cadrumo_runtime.commands.runtime_auth_credential as credential_bridge
from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.auth.auth_read_contracts import (
    AUTH_READ_OPERATION_DEFINITION_ID,
    AuthReadProjection,
    AuthReadRequest,
)
from cadrumo.application.auth.credential_operations import (
    AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
    AuthCredentialSaveResult,
)
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.tests.handed_pipe import handed_descriptor
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_runtime.commands.tests.config.runtime_cli import invoke_runtime_cli, unwrap_cli_result
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import (
    NativeCliProfileFixture,
    RuntimeFailureObservation,
    native_cli_profile_scope,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.usefixtures("authority_operation"),
]

_SYNTHETIC_SIGN_IN_TEXT = "synthetic-credential-set-password"


def _invoke(profile: NativeCliProfileFixture, *command: str):
    assert profile.label is not None
    close_active_bucket_session()
    result = invoke_runtime_cli(
        ("--language", "en", "--format", "json", "--profile", profile.label, "--profile-secrets-stdin", *command),
        input=json.dumps({"profile_passphrase": profile.passphrase}),
    )
    assert profile.passphrase not in result.output
    return result


def _set_through_descriptor(profile: NativeCliProfileFixture, provider: str, payload: str):
    """Stage the password on an inherited descriptor, since profile admission already reads stdin."""
    read_end, write_end = os.pipe()

    def feed() -> None:
        # A payload past the pipe buffer would block a same-thread write before the reader starts.
        try:
            with suppress(OSError):
                os.write(write_end, payload.encode("utf-8"))
        finally:
            os.close(write_end)

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        # The command closes the read end it consumes; only a still-unconsumed pipe is ours to close.
        with handed_descriptor(read_end):
            return _invoke(
                profile, "config", "auth", "credential", "set", "--provider", provider, "--secrets-fd", str(read_end)
            )
    finally:
        writer.join(timeout=10)
        assert not writer.is_alive()


def test_native_credential_set_saves_the_password_and_never_echoes_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real parser, secret channel, protected frame, worker and encrypted store, read back by readiness."""
    with native_cli_profile_scope(tmp_path) as profile:
        observations: list[RuntimeFailureObservation] = []
        profile.failure_observer = observations.append
        profile.register(
            label="native-credential-set",
            facts={
                "identity.name": "Synthetic",
                "identity.surnames": "Credential Set",
                "activities.description": "synthetic test profile",
            },
        )
        configured = _invoke(profile, "config", "auth", "configure", "--provider", "clave_permanente")
        assert configured.exit_code == 0, (configured.output, observations)

        saved: list[tuple[OperationTerminalCondition, OperationEffect, BaseModel]] = []
        satisfied: list[bool] = []

        def observe[ResultT: BaseModel](
            client: FrontendClient,
            payload: BaseModel,
            *,
            definition_id: str,
            subject_ref: str,
            result_type: type[ResultT],
            request_version: int,
            result_version: int,
            timeout: float,
            secret: bytearray | None = None,
        ) -> RegisteredOperationCompletion[ResultT]:
            completed = run_registered_operation(
                client,
                payload,
                definition_id=definition_id,
                subject_ref=subject_ref,
                result_type=result_type,
                request_version=request_version,
                result_version=result_version,
                timeout=timeout,
                secret=secret,
            )
            assert definition_id == AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID
            # The protected frame is wiped once it is sent, whatever the outcome.
            assert secret is not None and secret == bytes(len(secret))
            saved.append((completed.terminal_condition, completed.effect, completed.projection))
            readiness = run_registered_operation(
                client,
                AuthReadRequest(profile_id=client.profile_id, kind="sync_readiness"),
                definition_id=AUTH_READ_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(client.profile_id)),
                result_type=AuthReadProjection,
                request_version=1,
                result_version=1,
                timeout=60,
            ).projection.sync_readiness
            assert readiness is not None
            satisfied.extend(item.satisfied for item in readiness.requirements if item.field == "auth.password")
            return completed

        monkeypatch.setattr(credential_bridge, "run_registered_operation", observe)
        result = _set_through_descriptor(profile, "clave_permanente", json.dumps({"password": _SYNTHETIC_SIGN_IN_TEXT}))

        assert result.exit_code == 0, (result.output, observations)
        assert unwrap_cli_result(result) == {"provider": "clave_permanente", "saved": True}
        assert _SYNTHETIC_SIGN_IN_TEXT not in result.output
        assert len(saved) == 1
        condition, effect, projection = saved[0]
        assert condition is OperationTerminalCondition.SUCCEEDED
        assert effect is OperationEffect.UPDATED
        assert projection == AuthCredentialSaveResult(provider="clave_permanente")
        assert satisfied == [True]


def test_native_credential_set_refuses_a_malformed_secret_without_echo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A malformed payload refuses at the channel; nothing reaches the worker and nothing is echoed."""

    def no_submission(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a malformed secret must not reach the operation")

    payloads = {
        "duplicate-key": '{"password": "dup-first-value", "password": "dup-second-value"}',
        "missing-password": '{"passphrase": "wrong-field-value"}',
        "extra-field": json.dumps({"password": "extra-field-value", "user": "x"}),
        "empty": '{"password": ""}',
        "oversize": json.dumps({"password": "oversize-value" * 700}),
        "not-json": "plain-text-value",
    }
    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(
            label="native-credential-refusal",
            facts={"identity.name": "Synthetic", "identity.surnames": "Refusal", "activities.description": "Test"},
        )
        monkeypatch.setattr(credential_bridge, "run_registered_operation", no_submission)
        for case, payload in payloads.items():
            result = _set_through_descriptor(profile, "certificate", payload)
            # Exit 2 is a typed refusal; the operation stub would have failed the command otherwise.
            assert result.exit_code == 2, (case, result.output)
            assert "Traceback" not in result.output, case
            for value in ("dup-first-value", "dup-second-value", "wrong-field-value", "extra-field-value"):
                assert value not in result.output, (case, result.output)
            assert "oversize-value" not in result.output, case
            assert "plain-text-value" not in result.output, case
