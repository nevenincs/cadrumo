"""Opt-in OS-keychain lifecycle through installed runtime and real CLI processes.

Each invocation owns its runtime connection. Logout revokes shared human
sign-in while retaining the selected profile. A saved sign-in resumes without
a terminal; an explicit password authenticates afresh. These cases require a Windows
credential store and clean up their isolated profile UUIDs on every exit.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import reap_profile_session_keys
from cadrumo.core.redaction.rules import CLI_PROFILE_ID_PLACEHOLDER
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.tests.os_keychain_hook import require_os_credential_store
from cadrumo.tests.subprocess_cli import run_cadrumo_subprocess
from cadrumo_runtime.host.tests.frontend.cli.config.tests.isolated_storage_fixture import native_profile_view_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires installed Windows runtime"),
]

_CREDENTIAL_INPUT = "lifecycle-session-passphrase"

#: Storage-root directory name every test below provisions under ``tmp_path``.
_STORAGE_DIRNAME = "storage"


@pytest.fixture(autouse=True)
def _reap_session_keys(tmp_path: Path) -> Iterator[None]:
    """Return the OS keychain to its pre-test state after every test.

    These tests deliberately leave a logged-in profile behind (a login
    whose persistence is the assertion, a repeat login proving
    idempotence), and each run provisions a brand-new bucket uuid. Without
    this teardown every run deposits another permanent
    ``cadrumo:profile-session`` entry in the developer's real credential
    store. The reap runs in a fixture teardown rather than at the end of a
    test body so a FAILING test cleans up too.
    """
    try:
        yield
    finally:
        reap_profile_session_keys(tmp_path / _STORAGE_DIRNAME)


def _run(
    storage_root: Path,
    args: tuple[str, ...],
    *,
    with_passphrase: bool = False,
    as_json: bool = False,
    stdin_payload: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one real CLI invocation in a fresh interpreter.

    ``--format`` is a ROOT-level flag, so it is prepended ahead of the
    subcommand path rather than appended to it. ``with_passphrase`` decides
    whether separately governed substrate configuration is present; it is not
    a human password channel. These session assertions leave it withheld.
    """
    root_flags = ("--format", "json") if as_json else ()
    settings: dict[str, object] = {
        "cadrumo_storage_root": storage_root,
        "cadrumo_output_language": "en",
    }
    if with_passphrase:
        settings["cadrumo_secret_passphrase"] = _CREDENTIAL_INPUT
    return run_cadrumo_subprocess(
        [*root_flags, *args],
        settings=settings,
        env_strip_prefixes=("AEAT_", "CADRUMO_", "PYTEST_"),
        stdin_payload=stdin_payload,
        bootstrap_module="cadrumo_runtime.host.frontend.cli.bootstrap",
    )


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _envelope(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    """Parse the JSON envelope from a ``--format json`` invocation."""
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _create_profile(storage_root: Path) -> str:
    """Register one capsule through the current credential-only creation door."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    from cadrumo.adapters.persistence.storage.master_key.active_session import (
        close_active_bucket_session,
        current_active_bucket_session,
    )
    from cadrumo.application.user_profile.registration import register_profile_with_credentials
    from cadrumo.core.config import override_settings

    with override_settings(cadrumo_storage_root=storage_root):
        outcome = register_profile_with_credentials(
            label="session-operator",
            passphrase=_CREDENTIAL_INPUT,
            facts=(UserProfileFact(path="identity.name", value="Session Lifecycle Operator"),),
            profile_create_context=_profile_create_context_for_test,
            profile_decode_context=_profile_decode_context_for_test,
            authority=pinned_operation_for_tests(),
        )
        close_active_bucket_session()
        assert current_active_bucket_session() is None
    return outcome.bucket_id


def _session_record(storage_root: Path, bucket_id: str) -> Path:
    """Return the on-disk persisted-session path for ``bucket_id``."""
    from cadrumo.adapters.persistence.storage.custody.acceleration_receipt import profile_session_path

    return profile_session_path(storage_root=storage_root, profile_id=UUID(bucket_id))


@pytest.fixture
def runtime_profile(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """Register before opening the exact native runtime for each CLI process."""
    require_os_credential_store()
    storage_root = tmp_path / _STORAGE_DIRNAME
    storage_root.mkdir()
    bucket_id = _create_profile(storage_root)
    with native_profile_view_server(storage_root):
        yield storage_root, bucket_id


def _assert_logout_refused_without_proof(storage_root: Path, record: Path) -> None:
    # Registration selects the profile but mints no saved sign-in. Without
    # proof, logout cannot assert that it has revoked human access.
    assert not record.exists()
    first_logout = _run(storage_root, ("config", "logout"), as_json=True)
    assert first_logout.returncode == 2, _output(first_logout)
    first_error = json.loads(first_logout.stderr)["error"]
    assert first_error["code"] == "REFUSED_CLI_BOUNDARY"
    assert first_error["context"] == {"reason": "absent"}
    assert not record.exists()


def _login_over_secrets_channel(storage_root: Path, bucket_id: str, record: Path) -> subprocess.CompletedProcess[str]:
    # 1. login over the bounded strict-JSON secrets channel; the
    #    passphrase is never an argv value.
    logged_in = _run(
        storage_root,
        ("config", "login", bucket_id, "--secrets-stdin"),
        as_json=True,
        stdin_payload=json.dumps({"passphrase": _CREDENTIAL_INPUT}),
    )
    assert logged_in.returncode == 0, _output(logged_in)
    envelope = _envelope(logged_in)
    assert envelope["command"] == "config.login"
    result = envelope["result"]
    assert result["already_authenticated"] is False
    assert result["closed_previous_profile"] is None
    # The new payload field rides the envelope redaction funnel like
    # every other profile identifier: the raw UUID must never reach
    # stdout, so the emitted value is the placeholder, not the id.
    assert result["profile_id"] == CLI_PROFILE_ID_PLACEHOLDER
    assert bucket_id not in logged_in.stdout

    # 2. THE COUPLING: the envelope's persistence claim must match the
    #    filesystem. A login that reports a saved session without
    #    writing one -- or writes one while reporting otherwise --
    #    fails here on any host.
    persisted = result["session_persisted"]
    assert persisted is True
    assert record.is_file()
    return logged_in


def _resume_without_secrets(
    storage_root: Path, bucket_id: str
) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
    # 3. Separate unattended processes resume the actual saved proof and
    # read encrypted profile content without another password channel.
    resumed_before_logout = _run(storage_root, ("config", "login", bucket_id), as_json=True)
    assert resumed_before_logout.returncode == 0, _output(resumed_before_logout)
    assert _envelope(resumed_before_logout)["result"]["already_authenticated"] is True
    follow_on = _run(storage_root, ("config", "profile", "view"))
    assert follow_on.returncode == 0, _output(follow_on)
    assert "identity.name\tSession Lifecycle Operator" in follow_on.stdout
    return resumed_before_logout, follow_on


def _strong_logout_then_refused_resume(
    storage_root: Path, bucket_id: str, record: Path
) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
    # 4. Strong logout revokes human access, retaining only the target hint.
    logged_out = _run(storage_root, ("config", "logout"), as_json=True)
    assert logged_out.returncode == 0, _output(logged_out)
    logout_document = _envelope(logged_out)
    assert logout_document["result"]["scope"] == "profile_human_access"
    assert logout_document["result"]["human_receipt_revoked"] is True
    assert logout_document["result"]["automation_revoked"] is False
    assert logout_document["result"]["receipt_removed"] is True
    assert not record.exists()
    listed = _run(storage_root, ("config", "profile", "list"), as_json=True)
    assert listed.returncode == 0, _output(listed)
    assert [(item["name"], item["active"]) for item in _envelope(listed)["result"]["profiles"]] == [
        ("session-operator", True)
    ]

    again = _run(storage_root, ("config", "logout"), as_json=True)
    assert again.returncode == 2, _output(again)
    repeat = json.loads(again.stderr)["error"]
    assert repeat["code"] == "REFUSED_CLI_BOUNDARY" and repeat["context"] == {"reason": "absent"}
    assert not record.exists()

    resumed = _run(storage_root, ("config", "login", bucket_id), as_json=True)
    assert resumed.returncode == 2, _output(resumed)
    absent = json.loads(resumed.stderr)["error"]
    assert absent["code"] == "REFUSED_CLI_BOUNDARY"
    assert absent["action"]["failed_condition_id"] == "profile.human.input_channel_available"
    assert absent["action"]["evidence"][0]["values"]["password_channel_available"] is False
    assert not record.exists()
    return logged_out, again, resumed


def _reopen_with_password(
    storage_root: Path, bucket_id: str, record: Path
) -> tuple[subprocess.CompletedProcess[str], subprocess.CompletedProcess[str]]:
    reopened = _run(
        storage_root,
        ("config", "login", bucket_id, "--secrets-stdin"),
        as_json=True,
        stdin_payload=json.dumps({"passphrase": _CREDENTIAL_INPUT}),
    )
    assert reopened.returncode == 0, _output(reopened)
    reopened_result = _envelope(reopened)["result"]
    assert reopened_result["already_authenticated"] is False and reopened_result["session_persisted"] is True
    assert record.is_file()
    shown = _run(storage_root, ("config", "profile", "view"))
    assert shown.returncode == 0, _output(shown)
    assert "identity.name\tSession Lifecycle Operator" in shown.stdout
    return reopened, shown


@pytest.mark.os_keychain
class TestSessionLifecycle:
    """Actual OS-held receipt continuity across independently admitted commands."""

    def test_login_resume_and_logout_lifecycle(self, runtime_profile: tuple[Path, str]) -> None:
        """Fresh proof creates a receipt; cold reads resume it until strong sign-out."""
        storage_root, bucket_id = runtime_profile
        record = _session_record(storage_root, bucket_id)

        _assert_logout_refused_without_proof(storage_root, record)
        logged_in = _login_over_secrets_channel(storage_root, bucket_id, record)
        resumed_before_logout, follow_on = _resume_without_secrets(storage_root, bucket_id)
        logged_out, again, resumed = _strong_logout_then_refused_resume(storage_root, bucket_id, record)
        reopened, shown = _reopen_with_password(storage_root, bucket_id, record)
        for invocation in (logged_in, resumed_before_logout, follow_on, logged_out, again, resumed, reopened, shown):
            assert _CREDENTIAL_INPUT not in invocation.stdout + invocation.stderr

    def test_noninteractive_repeat_login_resumes_but_explicit_password_authenticates(
        self,
        runtime_profile: tuple[Path, str],
    ) -> None:
        """No-secret login resumes unchanged; a supplied password proves fresh admission."""
        storage_root, bucket_id = runtime_profile
        record = _session_record(storage_root, bucket_id)
        assert not record.exists()

        payload = json.dumps({"passphrase": _CREDENTIAL_INPUT})
        first = _run(
            storage_root,
            ("config", "login", bucket_id, "--secrets-stdin"),
            as_json=True,
            stdin_payload=payload,
        )
        assert first.returncode == 0, _output(first)
        first_result = _envelope(first)["result"]
        assert first_result["session_persisted"] is True
        original_receipt = record.read_bytes()

        second = _run(
            storage_root,
            ("config", "login", bucket_id),
            as_json=True,
        )
        assert second.returncode == 0, _output(second)
        second_result = _envelope(second)["result"]
        assert second_result["already_authenticated"] is True and second_result["session_persisted"] is True
        for field in ("authenticated_at", "idle_deadline", "absolute_deadline"):
            assert second_result[field] == first_result[field]
        assert record.read_bytes() == original_receipt

        explicit = _run(
            storage_root,
            ("config", "login", bucket_id, "--secrets-stdin"),
            as_json=True,
            stdin_payload=payload,
        )
        assert explicit.returncode == 0, _output(explicit)
        explicit_result = _envelope(explicit)["result"]
        assert explicit_result["already_authenticated"] is False and explicit_result["session_persisted"] is True
        assert record.is_file()
        assert record.read_bytes() != original_receipt
        assert explicit_result["authenticated_at"] != first_result["authenticated_at"]
        for invocation in (first, second, explicit):
            assert _CREDENTIAL_INPUT not in invocation.stdout + invocation.stderr
