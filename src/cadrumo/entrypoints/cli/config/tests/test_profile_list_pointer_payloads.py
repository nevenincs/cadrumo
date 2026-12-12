"""Strict JSON payload checks for the config profile list/sandbox pointer rows.

``ProfilePointerPayload`` and ``ConfigListResult`` used to accept plain,
unbounded ``str`` for identity/status/active-label fields. They now project
:class:`~cadrumo.application.workflow.ProfileBucketPointer`'s bounds directly
(a bounded non-blank label, a bounded non-blank bucket id, and the real
profile pointer identity and label), so a malformed row is refused rather than
listed.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ..profile_list_payloads import ConfigListResult, ProfilePointerPayload

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _pointer_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "name": "alice",
        "bucket_id": "b" * 32,
        "active": True,
    }
    base.update(overrides)
    return base


def test_profile_pointer_payload_round_trips_valid_row() -> None:
    """A valid pointer row carries bounded identity and label fields."""
    row = ProfilePointerPayload.model_validate(_pointer_kwargs())

    assert row.bucket_id == "b" * 32


def test_profile_pointer_payload_refuses_blank_name() -> None:
    with pytest.raises(ValidationError):
        ProfilePointerPayload.model_validate(_pointer_kwargs(name=""))


def test_profile_pointer_payload_refuses_blank_bucket_id() -> None:
    with pytest.raises(ValidationError):
        ProfilePointerPayload.model_validate(_pointer_kwargs(bucket_id=""))


def test_profile_pointer_payload_refuses_legacy_status_field() -> None:
    """The unauthenticated pointer projection has no lifecycle field."""
    with pytest.raises(ValidationError):
        ProfilePointerPayload.model_validate(_pointer_kwargs(status="active"))


def test_config_list_result_accepts_no_active_profile() -> None:
    result = ConfigListResult(active_profile=None, profiles=[])

    assert result.active_profile is None
    assert result.profiles == []


def test_config_list_result_refuses_empty_active_profile_label() -> None:
    """An empty-but-present active-profile label is refused, not listed as active."""
    with pytest.raises(ValidationError):
        ConfigListResult(active_profile="", profiles=[])


def test_config_list_result_round_trips_valid_row() -> None:
    result = ConfigListResult(
        active_profile="alice",
        profiles=[ProfilePointerPayload.model_validate(_pointer_kwargs())],
    )

    assert result.active_profile == "alice"
    assert result.profiles[0].name == "alice"


def test_profile_list_lines_name_an_unconfirmed_save_under_its_row() -> None:

    from cadrumo.application.user_profile.profile_summary import ProfileListingResult, ProfileListingRow
    from cadrumo.core.i18n.render import tr

    from ..profile_list_cli import profile_list_lines

    listing = ProfileListingResult(
        active_profile="alice",
        profiles=(
            ProfileListingRow(
                name="alice",
                bucket_id="0b2a7c64-3f0e-4d5a-9c1b-6e8d4f2a1b30",
                active=True,
                publication_unconfirmed=True,
            ),
            ProfileListingRow(name="bob", bucket_id="5c9e1d27-8a4b-4f63-b0d2-7e3f6a9c4d81", active=False),
        ),
    )

    lines = profile_list_lines(listing)

    notice = tr("cli.config.profile.list.publication_unconfirmed_line", profile="alice")
    assert notice != "cli.config.profile.list.publication_unconfirmed_line"
    assert "alice" in notice
    assert lines == ["active_profile\talice", "*\talice", f" \t{notice}", " \tbob"]
    assert ConfigListResult.model_validate(listing.model_dump(mode="json")).profiles[0].publication_unconfirmed is True
