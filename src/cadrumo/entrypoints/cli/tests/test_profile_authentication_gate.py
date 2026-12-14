"""Focused parsed-dispatch proof for the root profile-authentication gate."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_authentication_notice import (
    drain_profile_authentication_notices,
    stage_profile_session_not_persisted_notice,
)
from cadrumo_client.commands.secure_input import (
    InputSourceIdentity,
    MachineSecretChannel,
    MachineSecretSelection,
    ProfileSecretChannel,
    ProfileSecretSelection,
    compare_input_sources,
)
from cadrumo_client.commands.sign_in_refusal_projection import session_refusal_translation_key
from cadrumo_client.commands.windows_secret_channels import descriptor_from_inherited_handle
from cadrumo_client.contracts.command_ports import ProfileAuthenticationPosture

from ....application.user_profile.profile_schema_migration import drain_migration_cleared_paths
from ....core.config import override_settings
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import lookup_translation, tr
from ....core.profile_session import ProfileSessionRefusalReason
from ....domain.calculations.registry import authority as registry_authority
from .. import profile_authentication_gate
from ..command_specs import COMMAND_GRAPH
from ..errors import render_error_payload
from ..profile_authentication_gate import preflight_sources, profile_authentication_gate_uses_profile_connection

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _leaf(identity: str):
    return COMMAND_GRAPH.by_schema_identity()[identity]


def test_censo_file_preview_keeps_local_profile_admission_and_apply_uses_runtime() -> None:
    spec = COMMAND_GRAPH.node("config_profile_censo_import").spec
    assert not profile_authentication_gate_uses_profile_connection(spec, {"apply": False})
    assert profile_authentication_gate_uses_profile_connection(spec, {"apply": True})


@pytest.mark.parametrize(
    ("root", "leaf"),
    (
        (
            ProfileSecretSelection(ProfileSecretChannel.STDIN),
            MachineSecretSelection(MachineSecretChannel.STDIN),
        ),
        (
            ProfileSecretSelection(ProfileSecretChannel.FILE_DESCRIPTOR, descriptor=0),
            MachineSecretSelection(MachineSecretChannel.STDIN),
        ),
        (
            ProfileSecretSelection(ProfileSecretChannel.STDIN),
            MachineSecretSelection(MachineSecretChannel.FILE_DESCRIPTOR, descriptor=0),
        ),
    ),
)
def test_cross_scope_stdin_identity_collision_refuses_before_any_read(
    root: ProfileSecretSelection,
    leaf: MachineSecretSelection,
) -> None:

    with pytest.raises(CliRefusedBoundaryError) as caught:
        preflight_sources(root=root, leaf=leaf)

    assert caught.value.translated_message is not None
    assert caught.value.translated_message.endswith("profile_secrets_stdin_collision")


def test_cross_scope_same_descriptor_refuses() -> None:
    root = ProfileSecretSelection(ProfileSecretChannel.FILE_DESCRIPTOR, descriptor=7)

    with pytest.raises(CliRefusedBoundaryError) as caught:
        preflight_sources(
            root=root,
            leaf=MachineSecretSelection(MachineSecretChannel.FILE_DESCRIPTOR, descriptor=7),
        )
    assert caught.value.translated_message is not None
    assert caught.value.translated_message.endswith("profile_secrets_fd_collision")


def test_cross_scope_unverified_source_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        profile_authentication_gate, "compare_input_sources", lambda *_fds: InputSourceIdentity.UNVERIFIED
    )
    with pytest.raises(CliRefusedBoundaryError) as caught:
        preflight_sources(
            root=ProfileSecretSelection(ProfileSecretChannel.FILE_DESCRIPTOR, descriptor=7),
            leaf=MachineSecretSelection(MachineSecretChannel.STDIN),
        )

    assert caught.value.translated_message == "cli.config.custody.errors.profile_secrets_source_unverified"


def test_distinct_redirected_files_are_verified_without_reading(tmp_path: Path) -> None:
    first_path, second_path = tmp_path / "first.json", tmp_path / "second.json"
    first_path.write_bytes(b"{}")
    second_path.write_bytes(b"{}")
    with first_path.open("rb") as first, second_path.open("rb") as second:
        assert compare_input_sources(first.fileno(), second.fileno()) is InputSourceIdentity.DISTINCT
        assert first.tell() == second.tell() == 0


def test_tax_graph_excludes_runtime_rotation_and_keeps_profile_view_admitted() -> None:
    assert "config.passphrase.change" not in COMMAND_GRAPH.by_schema_identity()
    show = _leaf("config.profile.view")

    assert show.profile_authentication is not ProfileAuthenticationPosture.SELF_AUTHENTICATING


def test_every_resume_refusal_reason_has_an_operator_diagnostic() -> None:
    for reason in ProfileSessionRefusalReason:
        key = session_refusal_translation_key(reason)
        assert key in {
            "cli.config.errors.profile_session_absent",
            "cli.config.errors.profile_session_custody_changed",
            "cli.config.errors.profile_session_expired",
            "cli.config.errors.profile_session_outdated",
            "cli.config.errors.profile_session_unreadable",
            "errors.auth.auth_storage_keyring_unavailable",
        }, reason
        for language in OutputLanguage:
            assert bool(lookup_translation(key, locale=language.value)), (reason, language)


@pytest.mark.parametrize("language", tuple(OutputLanguage))
def test_root_profile_authentication_diagnostics_are_localised(language: OutputLanguage) -> None:
    with override_settings(cadrumo_output_language=language):
        with pytest.raises(CliRefusedBoundaryError) as caught:
            preflight_sources(
                root=ProfileSecretSelection(ProfileSecretChannel.STDIN),
                leaf=MachineSecretSelection(MachineSecretChannel.STDIN),
            )
        rendered = render_error_payload(caught.value, as_json=True)
    payload = json.loads(rendered)
    assert "profile_secrets_stdin_collision" not in payload["error"]["message"]
    assert "profile_passphrase" not in rendered


def test_non_persistence_notice_is_delivered_on_a_post_login_refusal() -> None:
    drain_profile_authentication_notices()
    stage_profile_session_not_persisted_notice()
    rendered = render_error_payload(
        CliRefusedBoundaryError(translated_message="cli.config.custody.errors.profile_secrets_unused"),
        as_json=True,
        command="config.profile.view",
    )
    payload = json.loads(rendered)
    assert [notice["code"] for notice in payload["notices"]] == ["config.login.session_not_persisted"]
    # Authentication supplied to one command is process-scoped by design, so the
    # notice states that and never blames a keychain it did not consult.
    assert [notice["message"] for notice in payload["notices"]] == [
        tr("cli.config.login.notices.session_invocation_scoped")
    ]
    assert payload["error"]["code"] == "REFUSED_CLI_BOUNDARY"
    assert drain_profile_authentication_notices() == ()


def test_error_renderer_does_not_open_unreadable_authority_without_migration_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drain_migration_cleared_paths()

    def unreadable_authority():
        pytest.fail("error rendering should not read authority when there are no migration notices")

    monkeypatch.setattr(registry_authority, "bundled_indexed_authority", unreadable_authority)
    rendered = render_error_payload(
        CliRefusedBoundaryError(translated_message="cli.config.custody.errors.profile_secrets_unused"),
        as_json=True,
    )

    assert json.loads(rendered)["error"]["code"] == "REFUSED_CLI_BOUNDARY"


def test_non_persistence_notice_uses_the_notice_transport_in_text_refusals() -> None:
    drain_profile_authentication_notices()
    stage_profile_session_not_persisted_notice()
    rendered = render_error_payload(
        CliRefusedBoundaryError(translated_message="cli.config.custody.errors.profile_secrets_unused"),
        as_json=False,
        command="config.profile.view",
    )
    assert rendered.startswith("notice\tconfig.login.session_not_persisted\t")
    assert drain_profile_authentication_notices() == ()


@pytest.mark.parametrize("as_json", (True, False))
def test_click_terminal_refusal_drains_the_notice_once(as_json: bool, run_cadrumo_cli: Callable[..., Result]) -> None:
    drain_profile_authentication_notices()
    stage_profile_session_not_persisted_notice()
    arguments = ["config", "profile", "view", "--not-a-real-option"]
    if as_json:
        arguments[:0] = ["--format", "json"]
    refused = run_cadrumo_cli(arguments)
    assert refused.exit_code == 2
    assert refused.output.count("config.login.session_not_persisted") == 1

    next_refusal = run_cadrumo_cli(arguments)
    assert next_refusal.exit_code == 2
    assert "config.login.session_not_persisted" not in next_refusal.output


def test_windows_handle_bootstrap_does_not_claim_numeric_fd_inheritance_on_posix() -> None:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        read_descriptor, write_descriptor = os.pipe()
        os.close(write_descriptor)
        import msvcrt

        source_handle = msvcrt.get_osfhandle(read_descriptor)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # reason: Windows-only HANDLE ownership proof
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.DuplicateHandle.argtypes = [
            wintypes.HANDLE,
            wintypes.HANDLE,
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.DuplicateHandle.restype = wintypes.BOOL
        process = kernel32.GetCurrentProcess()
        inherited_handle = wintypes.HANDLE()
        duplicated = kernel32.DuplicateHandle(
            process,
            wintypes.HANDLE(source_handle),
            process,
            ctypes.byref(inherited_handle),
            0,
            True,
            2,  # DUPLICATE_SAME_ACCESS
        )
        os.close(read_descriptor)
        assert duplicated
        assert inherited_handle.value is not None
        descriptor = descriptor_from_inherited_handle(inherited_handle.value)
        assert descriptor >= 0
        os.close(descriptor)
    else:
        with pytest.raises(RuntimeError, match="only available on Windows"):
            descriptor_from_inherited_handle(7)
