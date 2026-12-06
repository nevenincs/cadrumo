"""The NIE support number is set and read back through the censal CLI's Cl@ve setup, with native custody."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.application.auth.sync_readiness import AuthSyncReadiness
from cadrumo.core.auth_provider import AuthProviderKind, ClaveMovilRoute
from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from cadrumo.core.i18n.render import tr
from cadrumo.entrypoints.cli.config import censo_authentication

from .cli_fixture_worlds import RegisteredCliProfile, cli_world_provider, invoke_joined_cli

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

_NIE = "X1234567L"
"""A synthetic checksum-valid NIE."""
_SUPPORT = "auth.numero_soporte"


def _invoke(profile: RegisteredCliProfile, *command: str):
    """Invoke the AEAT executable's real command graph, with native profile admission."""
    assert profile.label is not None
    close_active_bucket_session()
    arguments = ["--language", "en", "--profile", profile.label, "--profile-secrets-stdin"]
    result = invoke_joined_cli([*arguments, *command], input=json.dumps({"profile_passphrase": profile.passphrase}))
    assert profile.passphrase not in result.output
    return result


def _support(readiness: AuthSyncReadiness) -> bool:
    return next(item.satisfied for item in readiness.requirements if item.field == _SUPPORT)


def test_cli_saves_reads_back_and_refuses_a_nie_support_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Terminal input only is supplied; admission, the field mutation, the worker and the readback are real.

    The last readiness the pull reads is reported not ready, so a complete
    Cl@ve setup stops before any sign-in: the test reaches no AEAT host.
    """
    original = censo_authentication.read_censo_auth
    seen: list[AuthSyncReadiness] = []
    typed: list[str] = []

    def observe(client):
        readiness = original(client)
        seen.append(readiness)
        return readiness.model_copy(update={"ready": False})

    def prompt(text: str, *_args, **_kwargs) -> str:
        if text == tr("cli.censo_auth.route"):
            return ClaveMovilRoute.APP_REQUEST.value
        return AuthProviderKind.CLAVE_MOVIL.value

    def secret(text: str) -> str:
        return typed.pop(0) if text == tr("cli.censo_auth.field", field=_SUPPORT) else ""

    monkeypatch.setattr(censo_authentication, "read_censo_auth", observe)
    monkeypatch.setattr(censo_authentication, "terminal_can_prompt_for_secrets", lambda: True)
    monkeypatch.setattr(censo_authentication.typer, "prompt", prompt)
    monkeypatch.setattr(censo_authentication.typer, "confirm", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(censo_authentication, "prompt_secret_no_echo", secret)
    facts = {
        "identity.name": "Synthetic",
        "identity.surnames": "Soporte Nie",
        "identity.tax_id": _NIE,
        "activities.description": "synthetic test profile",
    }
    with cli_world_provider().native_profile(tmp_path) as profile:
        observations: list[object] = []
        profile.observe_failures(observations.append)
        profile.register(label="native-censo-support", facts=facts)

        typed.append("235566")
        refused = _invoke(profile, "config", "profile", "censo", "pull", "--configure-auth")
        assert refused.exit_code != 0, (refused.output, observations)
        # The product says what the support number takes; the value typed is never echoed.
        # The worker words the format in the profile's own language.
        assert any(
            tr("profile.schema.field.auth.numero_soporte.format", locale=language) in refused.output
            for language in SUPPORTED_OUTPUT_LANGUAGES
        ), refused.output
        assert "235566" not in refused.output
        assert not _support(seen[-1])

        typed.append("E235566")
        saved = _invoke(profile, "config", "profile", "censo", "pull", "--configure-auth")
        assert saved.exit_code != 0, (saved.output, observations)
        assert tr("profile.schema.field.auth.numero_soporte.format", locale="en") in saved.output
        assert "E235566" not in saved.output
        assert "E00235566" not in saved.output
        # Read back by the worker from the encrypted profile: the support number is now held.
        reread = _invoke(profile, "config", "profile", "censo", "pull")
        assert reread.exit_code != 0
        assert _support(seen[-1])
        assert seen[-1].ready
        assert not typed
