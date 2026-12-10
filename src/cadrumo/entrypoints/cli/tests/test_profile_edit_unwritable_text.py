"""`config profile edit` refuses a character profile text never holds in keyed words, before any submission."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.core.i18n.render import tr
from cadrumo.entrypoints.cli.tests.cli_fixture_worlds import RegisteredCliProfile, cli_world_provider, invoke_joined_cli

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
]

_STORED = "synthetic stored activity"


def _invoke(profile: RegisteredCliProfile, *command: str) -> Result:
    assert profile.label is not None
    close_active_bucket_session()
    result = invoke_joined_cli(
        ["--language", "en", "--profile", profile.label, "--profile-secrets-stdin", "--format", "json", *command],
        input=json.dumps({"profile_passphrase": profile.passphrase}),
    )
    assert profile.passphrase not in result.output
    return result


def _view(profile: RegisteredCliProfile) -> str:
    result = _invoke(profile, "config", "profile", "view")
    assert result.exit_code == 0, type(result.exception).__name__
    return result.output


@pytest.mark.parametrize(
    ("character", "message_key"),
    [
        ("\ud800", "application.user_profile.errors.profile_text_lone_surrogate"),
        ("\x07", "application.user_profile.errors.profile_text_control_character"),
    ],
)
def test_an_unwritable_character_is_refused_in_keyed_words_and_nothing_is_submitted(
    tmp_path: Path, character: str, message_key: str
) -> None:
    with cli_world_provider().native_profile(tmp_path) as profile:
        profile.register(
            label="unwritable-text-profile",
            facts={
                "identity.name": "Synthetic",
                "identity.surnames": "Profile Text",
                "activities.description": _STORED,
            },
        )
        before = _view(profile)

        refused = _invoke(profile, "config", "profile", "edit", "--quiet", "--activity", f"secret{character}value")

        assert refused.exit_code != 0
        assert "secret" not in refused.output
        error = json.loads(refused.output)["error"]
        # A refusal from a submitted operation would carry its operation identity and settlement.
        assert error["context"] == {"field": error["context"]["field"], "path": "activities.description"}
        assert error["code"] == "REFUSED_PROFILE_SCHEMA_VALIDATION"
        assert error["message"] == tr(message_key, locale="en", field=error["context"]["field"])
        assert _view(profile) == before


@pytest.mark.parametrize(
    ("character", "message_key"),
    [
        ("\ud800", "application.user_profile.errors.profile_text_lone_surrogate"),
        ("\x07", "application.user_profile.errors.profile_text_control_character"),
    ],
)
def test_an_unwritable_character_in_the_election_ejercicio_is_refused_in_keyed_words_and_nothing_is_submitted(
    tmp_path: Path, character: str, message_key: str
) -> None:
    with cli_world_provider().native_profile(tmp_path) as profile:
        profile.register(
            label="unwritable-ejercicio-profile",
            facts={"identity.name": "Synthetic", "identity.surnames": "Profile Text"},
        )
        before = _view(profile)

        refused = _invoke(
            profile,
            "config",
            "profile",
            "edit",
            "--quiet",
            "--irpf-activity-income-imputation-criterion",
            "devengo",
            "--irpf-activity-income-imputation-year",
            f"20{character}26",
        )

        assert refused.exit_code != 0
        error = json.loads(refused.output)["error"]
        # A refusal from a submitted operation would carry its operation identity and settlement.
        assert error["context"] == {
            "field": error["context"]["field"],
            "path": "irpf.activity_income_imputation_criterion",
        }
        assert error["code"] == "REFUSED_PROFILE_SCHEMA_VALIDATION"
        assert error["message"] == tr(message_key, locale="en", field=error["context"]["field"])
        assert _view(profile) == before
