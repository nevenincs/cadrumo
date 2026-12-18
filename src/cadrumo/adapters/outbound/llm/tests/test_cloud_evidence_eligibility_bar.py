"""The per-profile cloud evidence upload capability: default off, locked off by the off-host bar.

**Default off.** ``cloud_evidence_upload`` is the only
:class:`~core.ServiceCapability` whose ``default_enabled`` is ``False``: an
unanswered question there would decide by silence that a taxpayer's document may
leave the machine.

**Locked off by the off-host bar.** The bar is applied BEFORE the profile fact is read, so an
explicit opt-in is unreachable rather than overridden -- the difference between
a bar and a strong default.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from cadrumo.application.user_profile.capabilities import CapabilitySource, resolve_capability
from cadrumo.core.capabilities import ServiceCapability
from cadrumo.core.config import Settings, load_settings
from cadrumo.domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
)

_FILING_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_NOW = datetime(_FILING_YEAR, 6, 15, 10, 0, tzinfo=UTC)


def _record(*facts: UserProfileFact) -> UserProfileRecord:
    return create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id="19191919-1919-4191-8191-191919191919",
        facts=facts,
        created_at=_NOW,
        updated_at=_NOW,
        context=leased_profile_create_context(),
    )


def _permitting_settings(*, barred: bool = False) -> Settings:
    return Settings(cadrumo_evidence_off_host_barred=barred, cadrumo_evidence_cloud_upload_permitted=True)


# ------------------------------------------------------------------ #
# Default off, and locked off by the bar                              #
# ------------------------------------------------------------------ #


def test_cloud_evidence_upload_is_the_one_capability_defaulting_off() -> None:
    off = {capability for capability in ServiceCapability if not capability.default_enabled}
    assert off == {ServiceCapability.CLOUD_EVIDENCE_UPLOAD}


def test_an_untouched_profile_is_not_eligible() -> None:
    resolved = resolve_capability(
        ServiceCapability.CLOUD_EVIDENCE_UPLOAD,
        profile_record=None,
        settings=load_settings(),
    )

    assert resolved.enabled is False
    assert resolved.source is CapabilitySource.DEFAULT


def test_the_off_host_bar_bars_the_capability_over_an_explicit_profile_opt_in() -> None:
    """The bar wins over the profile's opt-in, not the other way round."""
    record = _record(UserProfileFact(path="capabilities.cloud_evidence_upload", value=True))

    resolved = resolve_capability(
        ServiceCapability.CLOUD_EVIDENCE_UPLOAD,
        profile_record=record,
        settings=_permitting_settings(barred=True),
    )

    assert resolved.enabled is False
    assert resolved.source is CapabilitySource.SAFETY_FLOOR

    # The positive control: the same opt-in DOES take effect without the bar, so
    # the refusal above is the bar's and not a fact that failed to parse.
    without_bar = resolve_capability(
        ServiceCapability.CLOUD_EVIDENCE_UPLOAD,
        profile_record=record,
        settings=_permitting_settings(),
    )
    assert without_bar.enabled is True
    assert without_bar.source is CapabilitySource.PROFILE
