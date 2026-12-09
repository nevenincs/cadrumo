"""Repeat the durability fence of a published create capsule until the disk confirms it.

A create transaction publishes its capsule with one rename and then fences that
rename to disk.  When the fence fails the capsule is complete and stays where it
is: it is never removed or rolled back, and the create still completes.  Its
journal carries ``publication_unconfirmed`` and every later access under the
profile's custody lock fences it again, until one succeeds and clears it.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ...core.logging import get_logger
from .custody_crypto_contracts import ProfileCustodyPublicationUnconfirmedError
from .custody_ports import ProfileCustodyPort
from .custody_repository import ProfileCustodyTransactionRepository
from .custody_transactions import ProfileCustodyTransactionJournal, ProfileCustodyTransactionState

_log = get_logger(__name__)


def create_publication_needs_fence(
    journal: ProfileCustodyTransactionJournal,
    *,
    custody: ProfileCustodyPort,
    root: Path,
) -> bool:
    """Whether a committed create capsule still lacks a successful durability fence.

    ``STAGE_VERIFIED`` beside a committed capsule is what a crash between the
    rename and its journal update leaves, so it is as unconfirmed as a recorded
    fence failure.  The adapter's marker answers for a journal update lost
    after the flag was cleared or before it was set.
    """
    return (
        journal.publication_unconfirmed
        or journal.state is ProfileCustodyTransactionState.STAGE_VERIFIED
        or custody.publication_unconfirmed(journal.profile_id, root=root)
    )


def fence_create_publication(
    *,
    custody: ProfileCustodyPort,
    root: Path,
    journal: ProfileCustodyTransactionJournal,
    instant: datetime,
) -> ProfileCustodyTransactionJournal:
    """Fence a committed create capsule again and return the journal that records the outcome.

    The caller holds the profile's custody lock, has established that the
    committed capsule belongs to ``journal``, and saves the returned journal.
    The capsule is kept whatever the fence reports.
    """
    try:
        custody.refence_committed(journal.profile_id, root=root)
    except ProfileCustodyPublicationUnconfirmedError:
        _log.warning("profile custody capsule is published but its durability fence failed; it is kept")
        return journal.with_update(publication_unconfirmed=True, updated_at=instant)
    return journal.with_update(publication_unconfirmed=False, updated_at=instant)


def publish_create_capsule(
    *,
    custody: ProfileCustodyPort,
    root: Path,
    journal: ProfileCustodyTransactionJournal,
    instant: datetime,
) -> ProfileCustodyTransactionJournal:
    """Publish a verified create stage; return the journal marking the capsule published.

    A failed fence after the rename does not fail the create: the returned
    journal carries ``publication_unconfirmed``.
    """
    try:
        custody.publish_staged(profile_id=journal.profile_id, transaction_id=journal.transaction_id, root=root)
    except ProfileCustodyPublicationUnconfirmedError:
        _log.warning("profile custody capsule is published but its durability fence failed; it is kept")
        unconfirmed = True
    else:
        unconfirmed = False
    return journal.with_update(
        state=ProfileCustodyTransactionState.CAPSULE_PUBLISHED,
        publication_unconfirmed=unconfirmed,
        updated_at=instant,
    )


def record_create_publication_fence(
    *,
    custody: ProfileCustodyPort,
    repository: ProfileCustodyTransactionRepository,
    root: Path,
    journal: ProfileCustodyTransactionJournal,
    instant: datetime,
) -> ProfileCustodyTransactionJournal:
    """Fence again when the committed capsule needs it, saving the journal only when it changes."""
    if not create_publication_needs_fence(journal, custody=custody, root=root):
        return journal
    fenced = fence_create_publication(custody=custody, root=root, journal=journal, instant=instant)
    if fenced.state is ProfileCustodyTransactionState.STAGE_VERIFIED:
        fenced = fenced.with_update(state=ProfileCustodyTransactionState.CAPSULE_PUBLISHED, updated_at=instant)
    repository.save_journal(fenced)
    return fenced


__all__ = [
    "create_publication_needs_fence",
    "fence_create_publication",
    "publish_create_capsule",
    "record_create_publication_fence",
]
