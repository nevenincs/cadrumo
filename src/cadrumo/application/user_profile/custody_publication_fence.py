"""Repeat the durability fence of a published create capsule until the disk confirms it.

A create transaction publishes its capsule with one rename and then fences that
rename to disk.  When the fence fails the capsule is complete and stays where
it is: it is never removed or rolled back.  Its journal records
``CAPSULE_PUBLICATION_UNCONFIRMED`` and every later access under the profile's
custody lock fences it again, until one succeeds and the state is cleared.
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

UNCONFIRMED_CREATE_PUBLICATION_STATES = frozenset(
    {
        ProfileCustodyTransactionState.STAGE_VERIFIED,
        ProfileCustodyTransactionState.CAPSULE_PUBLICATION_UNCONFIRMED,
    }
)
"""Create states that, beside a committed capsule, mean its rename was never confirmed durable.

``STAGE_VERIFIED`` is the state a crash between the rename and its journal
update leaves behind, so it is as unconfirmed as a recorded fence failure.
"""


def record_unconfirmed_create_publication(
    *,
    repository: ProfileCustodyTransactionRepository,
    journal: ProfileCustodyTransactionJournal,
    instant: datetime,
) -> ProfileCustodyTransactionJournal:
    """Journal that the create capsule is published but not yet confirmed durable."""
    _log.warning("profile custody capsule is published but its durability fence failed; it is kept")
    if journal.state is ProfileCustodyTransactionState.CAPSULE_PUBLICATION_UNCONFIRMED:
        return journal
    unconfirmed = journal.with_update(
        state=ProfileCustodyTransactionState.CAPSULE_PUBLICATION_UNCONFIRMED,
        updated_at=instant,
    )
    repository.save_journal(unconfirmed)
    return unconfirmed


def confirm_create_publication(
    *,
    custody: ProfileCustodyPort,
    repository: ProfileCustodyTransactionRepository,
    root: Path,
    journal: ProfileCustodyTransactionJournal,
    instant: datetime,
) -> None:
    """Fence a renamed create capsule again; journal the unconfirmed state and raise while it fails.

    The caller holds the profile's custody lock and has established that the
    committed capsule belongs to ``journal``.  Success is the caller's to
    journal, because what follows confirmation differs between a resumed
    create and a later access.
    """
    try:
        custody.refence_committed(journal.profile_id, root=root)
    except ProfileCustodyPublicationUnconfirmedError:
        record_unconfirmed_create_publication(repository=repository, journal=journal, instant=instant)
        raise


__all__ = [
    "UNCONFIRMED_CREATE_PUBLICATION_STATES",
    "confirm_create_publication",
    "record_unconfirmed_create_publication",
]
