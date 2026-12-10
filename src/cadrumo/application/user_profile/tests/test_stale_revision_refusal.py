"""A profile write that lost to another write is refused naming the revision a retry expects."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.application.operations.settlement_snapshot import settlement_log_level
from cadrumo.application.user_profile.capsule_record import ProfileRecordConflictError
from cadrumo.application.user_profile.stale_revision import (
    ProfileStaleRevisionError,
    profile_stale_revision_refusal,
)
from cadrumo.core.errors.error_codes import ErrorCategory, get_registered_error_code
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _stale_baseline_conflict(*, expected_revision: int, current_revision: int) -> ProfileRecordConflictError:
    """The conflict a judged baseline and a lost compare-and-swap raise: revisions only."""
    return ProfileRecordConflictError(
        "profile edit baseline is stale",
        context={
            "field_paths": ("identity.name",),
            "expected_revision": expected_revision,
            "current_revision": current_revision,
            "digest_matches": False,
        },
    )


def test_a_stale_baseline_becomes_the_refusal_naming_the_current_revision(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    conflict = _stale_baseline_conflict(expected_revision=19, current_revision=20)

    refusal = asyncio.run(
        profile_stale_revision_refusal(
            conflict,
            profile_id=uuid4(),
            expected_revision=19,
            profile_decode_context=authority_operation.profile_decode_context(),
        )
    )

    assert isinstance(refusal, ProfileStaleRevisionError)
    assert refusal.current_revision == 20
    registered = get_registered_error_code(refusal)
    assert registered.code == "REFUSED_PROFILE_STALE_REVISION"
    assert registered.category is ErrorCategory.REFUSED
    # A refusal that wrote nothing is logged at the level of an expected refusal, never as an error.
    assert settlement_log_level(OperationTerminalCondition.REFUSED, OperationEffect.NONE) < 30


def test_the_served_detail_names_both_revisions_and_no_digest() -> None:
    refusal = ProfileStaleRevisionError(expected_revision=19, current_revision=20)

    detail = build_operation_error_detail(refusal)

    assert detail is not None
    assert detail.error_code == "REFUSED_PROFILE_STALE_REVISION"
    assert detail.message_key == "errors.refused.refused_profile_stale_revision"
    context = {entry.key: entry.value for entry in detail.context}
    assert context == {"expected_revision": "19", "current_revision": "20"}
    english = tr(detail.message_key, locale="en", **context)
    assert "revision 20" in english
    assert "%{" not in english


def test_an_already_named_refusal_is_returned_unchanged(authority_operation: PinnedAuthorityOperation) -> None:
    refusal = ProfileStaleRevisionError(expected_revision=3, current_revision=5)

    mapped = asyncio.run(
        profile_stale_revision_refusal(
            refusal,
            profile_id=uuid4(),
            expected_revision=3,
            profile_decode_context=authority_operation.profile_decode_context(),
        )
    )

    assert mapped is refusal


def test_an_unreadable_profile_keeps_the_conflict_rather_than_naming_an_unread_revision(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    conflict = ProfileRecordConflictError("profile record revision compare-and-swap failed")

    # No record session serves this profile, so its current revision cannot be read.
    mapped = asyncio.run(
        profile_stale_revision_refusal(
            conflict,
            profile_id=uuid4(),
            expected_revision=3,
            profile_decode_context=authority_operation.profile_decode_context(),
        )
    )

    assert mapped is conflict
