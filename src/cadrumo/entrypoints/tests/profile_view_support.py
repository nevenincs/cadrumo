"""A profile registered through the production door, and its overview page read whole."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from ...application.user_profile.login_session import authenticate_profile_for_invocation
from ...application.user_profile.registration import register_profile_with_credentials
from ...application.user_profile.view_operation import (
    ProfileViewItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
)
from ...application.user_profile.view_reader import read_profile_view_page
from ...core.config import override_settings
from ...domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...domain.user_profile.values import UserProfileFact, UserProfileFactValue


@contextmanager
def registered_profile(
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
            authority=pinned_operation_for_tests(),
        )
        authenticate_profile_for_invocation(
            name=outcome.label,
            passphrase_callback=secret.__str__,
            profile_decode_context=operation.profile_decode_context(),
        )
        yield UUID(outcome.profile_id), operation


def overview_items(profile_id: UUID, operation: PinnedAuthorityOperation) -> tuple[ProfileViewItem, ...]:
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
