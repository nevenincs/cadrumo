"""What the profile overview page says about finishing an undeclared setup, against a real encrypted profile.

The page the desktop window reads serves either the details still missing or,
once none is, the one act that is left: declaring the setup complete. A profile
that still misses a detail is never offered that act, because the completion
would refuse it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ...adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from ...application.user_profile.view_operation import (
    ProfileViewItem,
    ProfileViewMissingItem,
    ProfileViewNoticeItem,
)
from ...application.user_profile.view_reader import (
    PROFILE_COMPLETE_SETUP_ACTION,
    SETUP_READY_TO_DECLARE_NOTICE_CODE,
)
from ...domain.calculations.registry.authority import bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.tests.tax_id_fixture import runtime_nif_check_letter
from ...domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from .profile_view_support import overview_items, registered_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


_NIF_NUMBER = 12345678


def _offers(items: tuple[ProfileViewItem, ...]) -> list[ProfileViewNoticeItem]:
    return [
        item
        for item in items
        if isinstance(item, ProfileViewNoticeItem) and item.code == SETUP_READY_TO_DECLARE_NOTICE_CODE
    ]


def test_a_profile_missing_a_detail_is_shown_the_detail_and_not_offered_the_completion(tmp_path: Path) -> None:
    with registered_profile(tmp_path, {}) as (profile_id, operation):
        items = overview_items(profile_id, operation)
        assert [item for item in items if isinstance(item, ProfileViewMissingItem)]
        assert _offers(items) == []


def test_a_filled_profile_is_offered_the_completion_it_then_takes_and_stops_offering(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        nif = f"{_NIF_NUMBER:08d}{runtime_nif_check_letter(_NIF_NUMBER)}"
    facts = {path: value for path, value in REQUIRED_PROFILE_PLACEHOLDERS.items() if value is not None and value != ""}
    with registered_profile(tmp_path, {**facts, "identity.tax_id": nif}) as (profile_id, operation):
        items = overview_items(profile_id, operation)
        assert not [item for item in items if isinstance(item, ProfileViewMissingItem)]
        offers = _offers(items)
        assert [offer.action for offer in offers] == [PROFILE_COMPLETE_SETUP_ACTION]
        assert offers[0].message

        # The offer is one the completion takes; once declared, it is gone.
        with bound_test_profile_record(profile_id) as repository:
            current = repository.load(profile_id)
            repository.complete_setup(
                profile_id,
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
            )
        assert _offers(overview_items(profile_id, operation)) == []
