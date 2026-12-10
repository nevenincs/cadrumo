"""One refusal for a profile write whose expected revision the profile has moved past."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from uuid import UUID

from .capsule_record import ProfileRecordConflictError

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority_artifact import ProfileDecodeContext


class ProfileStaleRevisionError(ProfileRecordConflictError):
    """A profile write expected a revision another write already replaced; nothing was written.

    It names the profile's current revision, so the caller re-reads the
    profile at that revision and submits its change again. Only revision
    numbers are carried: never values, field contents or content digests.
    """

    def __init__(self, *, expected_revision: int, current_revision: int) -> None:
        """Name the revision the write expected and the one the profile is at now."""
        super().__init__(
            "profile write expected a revision the profile has moved past",
            context={"expected_revision": expected_revision, "current_revision": current_revision},
            translated_message="errors.refused.refused_profile_stale_revision",
        )
        # Held privately: public attributes join the served error context.
        self._current_revision = current_revision

    @property
    def current_revision(self) -> int:
        """The revision the profile is at now, which a retry expects."""
        return self._current_revision


def profile_baseline_conflict(
    message: str, *, expected_revision: int, current_revision: int
) -> ProfileRecordConflictError:
    """The refusal for a write whose exact profile baseline is no longer the profile's.

    A moved revision is the stale-revision refusal naming the current one. A
    baseline at the current revision whose content differs names no revision
    a retry could expect, so it stays the conflict it is.
    """
    if expected_revision != current_revision:
        return ProfileStaleRevisionError(expected_revision=expected_revision, current_revision=current_revision)
    return ProfileRecordConflictError(message)


async def profile_stale_revision_refusal(
    conflict: ProfileRecordConflictError,
    *,
    profile_id: UUID,
    expected_revision: int,
    profile_decode_context: ProfileDecodeContext,
) -> ProfileRecordConflictError:
    """The stale-revision refusal for a profile write that lost its compare-and-swap.

    A stale baseline names the current revision it was judged against; a
    compare-and-swap lost at publication names none, so the profile is read
    again for it. When that read fails the conflict is returned unchanged,
    because a refusal must never name a revision nobody read.
    """
    if isinstance(conflict, ProfileStaleRevisionError):
        return conflict
    judged = (conflict.context or {}).get("current_revision")
    if isinstance(judged, int) and not isinstance(judged, bool):
        return ProfileStaleRevisionError(expected_revision=expected_revision, current_revision=judged)
    from .profile_record_repository import ProfileRecordRepository

    def current_revision() -> int:
        return (
            ProfileRecordRepository.for_current_session(profile_id, profile_decode_context=profile_decode_context)
            .load(profile_id)
            .record_revision
        )

    try:
        current = await asyncio.to_thread(current_revision)
    except Exception:
        # The conflict already settles the write as refused with nothing
        # written; an unreadable profile only withholds the revision.
        return conflict
    return ProfileStaleRevisionError(expected_revision=expected_revision, current_revision=current)


__all__ = ["ProfileStaleRevisionError", "profile_baseline_conflict", "profile_stale_revision_refusal"]
