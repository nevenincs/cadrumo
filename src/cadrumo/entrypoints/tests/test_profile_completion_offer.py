"""What the profile overview and status pages say about finishing an undeclared setup, against a real profile.

The page the desktop window reads serves either the details still missing or,
once none is, the one act that is left: declaring the setup complete. A profile
that still misses a detail is never offered that act, because the completion
would refuse it. The status page, the one a read that names no page gets,
serves the same offer, naming the registered operation that performs it.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest

from ...adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from ...application.user_profile.profile_operation_contracts import PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID
from ...application.user_profile.view_operation import (
    ProfileViewItem,
    ProfileViewMissingItem,
    ProfileViewNoticeItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
    ProfileViewStatusItem,
)
from ...application.user_profile.view_reader import (
    PROFILE_COMPLETE_SETUP_ACTION,
    SETUP_READY_TO_DECLARE_NOTICE_CODE,
    read_profile_view_page,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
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


def _status(profile_id: UUID, operation: PinnedAuthorityOperation) -> ProfileViewStatusItem:
    """The status page a read naming no page receives."""
    request = ProfileViewOperationRequest.model_validate({"profile_id": profile_id})
    assert request.page_kind is ProfileViewPageKind.STATUS
    page = read_profile_view_page(request, authority_operation=operation)
    assert page.outcome == "page", page.refusal_code
    assert page.page_kind is ProfileViewPageKind.STATUS
    (status,) = page.items
    assert isinstance(status, ProfileViewStatusItem)
    return status


def test_a_profile_missing_a_detail_is_shown_the_detail_and_not_offered_the_completion(tmp_path: Path) -> None:
    with registered_profile(tmp_path, {}) as (profile_id, operation):
        items = overview_items(profile_id, operation)
        assert [item for item in items if isinstance(item, ProfileViewMissingItem)]
        assert _offers(items) == []
        assert _offers(_status(profile_id, operation).notices) == []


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

        # The status page serves the same offer, naming the operation an agent submits.
        assert _offers(_status(profile_id, operation).notices) == offers
        action = offers[0].action
        assert action is not None
        assert action.operation_id == PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID

        # The offer is one the completion takes; once declared, it is gone.
        with bound_test_profile_record(profile_id) as repository:
            current = repository.load(profile_id)
            repository.complete_setup(
                profile_id,
                expected_revision=current.record_revision,
                expected_content_digest=current.content_digest,
            )
        assert _offers(overview_items(profile_id, operation)) == []
        assert _status(profile_id, operation).notices == ()
