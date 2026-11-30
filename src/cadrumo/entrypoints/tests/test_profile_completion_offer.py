"""What the profile overview page says about finishing an undeclared setup, against a real encrypted profile.

The page the desktop window reads serves either the details still missing or,
once none is, the one act that is left: declaring the setup complete. A profile
that still misses a detail is never offered that act, because the completion
would refuse it.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import pytest

from ...adapters.persistence.storage.tests.profile_capsule_runtime import bound_test_profile_record
from ...adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from ...application.user_profile.login_session import authenticate_profile_for_invocation
from ...application.user_profile.registration import register_profile_with_credentials
from ...application.user_profile.view_operation import (
    ProfileViewItem,
    ProfileViewMissingItem,
    ProfileViewNoticeItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
)
from ...application.user_profile.view_reader import (
    PROFILE_COMPLETE_SETUP_ACTION,
    SETUP_READY_TO_DECLARE_NOTICE_CODE,
    read_profile_view_page,
)
from ...core.config import override_settings
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.tests.tax_id_fixture import runtime_nif_check_letter
from ...domain.user_profile.tests.schema_value_support import REQUIRED_PROFILE_PLACEHOLDERS
from ...domain.user_profile.values import UserProfileFact, UserProfileFactValue

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


_NIF_NUMBER = 12345678


@contextmanager
def _registered(
    tmp_path: Path, facts: Mapping[str, UserProfileFactValue]
) -> Generator[tuple[UUID, PinnedAuthorityOperation]]:
    """A profile registered through the production door with ``facts``, its setup left undeclared."""
    secret = f"completion-offer-{tmp_path.name}"
    with (
        override_settings(cadrumo_output_language="", cadrumo_secret_passphrase=secret),
        isolated_profile_storage_root(tmp_path=tmp_path),
        bundled_indexed_authority().operation() as operation,
    ):
        outcome = register_profile_with_credentials(
            label="Completion offer",
            passphrase=secret,
            facts=tuple(UserProfileFact(path=path, value=value) for path, value in facts.items()),
            profile_create_context=operation.profile_create_context(),
            profile_decode_context=operation.profile_decode_context(),
        )
        authenticate_profile_for_invocation(
            name=outcome.label,
            passphrase_callback=secret.__str__,
            profile_decode_context=operation.profile_decode_context(),
        )
        yield UUID(outcome.profile_id), operation


def _overview(profile_id: UUID, operation: PinnedAuthorityOperation) -> tuple[ProfileViewItem, ...]:
    items: list[ProfileViewItem] = []
    cursor, pin = 0, {}
    while True:
        page = read_profile_view_page(
            ProfileViewOperationRequest.model_validate(
                {"profile_id": profile_id, "page_kind": ProfileViewPageKind.OVERVIEW, "cursor": cursor, **pin}
            ),
            authority_operation=operation,
        )
        assert page.outcome == "page", page.refusal_code
        items.extend(page.items)
        if page.next_cursor is None:
            return tuple(items)
        cursor = page.next_cursor
        pin = {"expected_revision": page.record_revision, "expected_content_digest": page.content_digest}


def _offers(items: tuple[ProfileViewItem, ...]) -> list[ProfileViewNoticeItem]:
    return [
        item
        for item in items
        if isinstance(item, ProfileViewNoticeItem) and item.code == SETUP_READY_TO_DECLARE_NOTICE_CODE
    ]


def test_a_profile_missing_a_detail_is_shown_the_detail_and_not_offered_the_completion(tmp_path: Path) -> None:
    with _registered(tmp_path, {}) as (profile_id, operation):
        items = _overview(profile_id, operation)
        assert [item for item in items if isinstance(item, ProfileViewMissingItem)]
        assert _offers(items) == []


def test_a_filled_profile_is_offered_the_completion_it_then_takes_and_stops_offering(tmp_path: Path) -> None:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        nif = f"{_NIF_NUMBER:08d}{runtime_nif_check_letter(_NIF_NUMBER)}"
    facts = {path: value for path, value in REQUIRED_PROFILE_PLACEHOLDERS.items() if value is not None and value != ""}
    with _registered(tmp_path, {**facts, "identity.tax_id": nif}) as (profile_id, operation):
        items = _overview(profile_id, operation)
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
        assert _offers(_overview(profile_id, operation)) == []
