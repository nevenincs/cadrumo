"""The filed-history pull's wallet target, read from the active profile's stored record."""

from __future__ import annotations

from datetime import date

import pytest

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile
from cadrumo.adapters.persistence.tests.runtime_profile_fixture import bucket_scoped_runtime_profile_fixture
from cadrumo.application.live.iva_wallet_target import resolve_iva_wallet_target
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.user_profile.tests.profile_creation_authority import profile_creation_context_for_test
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "7a1f0c3e-5b2d-4e8a-9c61-2d4b8e0f3a95"

wallet_profile = bucket_scoped_runtime_profile_fixture(_BUCKET_ID, autouse=False, name="wallet_profile")


def _seed(facts: tuple[UserProfileFact, ...]) -> None:
    with bundled_indexed_authority().operation():
        seed_test_profile_record(
            create_user_profile_record(
                context=profile_creation_context_for_test(),
                setup_state=ProfileSetupState.INCOMPLETE,
                profile_id=_BUCKET_ID,
                facts=facts,
            ),
        )


def test_a_quarterly_filer_is_read_for_the_quarter_whose_window_is_open(wallet_profile: TestRuntimeProfile) -> None:
    # Orden EHA/3786/2008 art. 7: a quarter is filed in the first twenty days
    # of the month after it, the fourth in the first thirty of January. Early
    # in November the third quarter's window has closed and the fourth is next.
    del wallet_profile
    _seed(persona_facts_beneath())
    with bundled_indexed_authority().operation() as operation:
        year = max(operation.supported_filing_years().years)
        target = resolve_iva_wallet_target(operation, date(year, 11, 5))

    assert target is not None
    assert (target.filing_year, target.registry_token) == (year, "4T")


def test_an_unanswered_monthly_filing_fact_serves_no_target(wallet_profile: TestRuntimeProfile) -> None:
    """REDEME enrolment selects monthly filing (RIVA art. 71.3); unanswered, the period cannot be named."""
    del wallet_profile
    _seed(persona_facts_beneath(without=("iva.redeme_enrolled",)))
    with bundled_indexed_authority().operation() as operation:
        year = max(operation.supported_filing_years().years)
        target = resolve_iva_wallet_target(operation, date(year, 11, 5))

    assert target is None
