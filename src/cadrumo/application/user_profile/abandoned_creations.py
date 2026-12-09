"""Profile creations a crash stopped before their capsule was published.

A create journals its transaction, stages the capsule beside the published
ones and publishes it with one rename. A crash before that rename leaves the
journal at ``PREPARED`` or ``STAGE_VERIFIED`` and the stage on disk, and no
profile exists that a sign-in could settle it through. Nothing else ever
removes such a stage, so this module names them and, only when the operator
confirms it, discards one: the stage, then its journal.

A creation is abandoned only while no custody transaction is running: every
transaction holds the custody locks for its whole span, so a held lock means
the create may still be in progress and it is neither offered nor discarded.
A published capsule is never touched; a create whose capsule exists is not
abandoned.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final
from uuid import UUID

from ...core.paths import effective_storage_root
from ...core.storage_taxonomy import StorageCategory
from ...core.storage_taxonomy_locations import storage_location
from .custody_ports import ProfileCustodyPort, profile_custody_port
from .custody_repository import ProfileCustodyTransactionRepository, unheld_profile_custody_transaction_lock
from .custody_transactions import (
    ProfileCustodyTransactionCorruptError,
    ProfileCustodyTransactionJournal,
    ProfileCustodyTransactionOperation,
    ProfileCustodyTransactionState,
)

_UNPUBLISHED_STATES: Final[frozenset[ProfileCustodyTransactionState]] = frozenset(
    {ProfileCustodyTransactionState.PREPARED, ProfileCustodyTransactionState.STAGE_VERIFIED}
)
_JOURNAL_SUFFIX: Final[str] = ".json"


@dataclass(frozen=True, slots=True)
class AbandonedProfileCreation:
    """One create stopped before publication, with the paths discarding it removes."""

    transaction_id: UUID
    profile_id: UUID
    started_at: datetime
    stage: Path | None
    """The stage directory, or ``None`` when only the journal survived."""
    journal: Path


def abandoned_profile_creations(root: Path | None = None) -> tuple[AbandonedProfileCreation, ...]:
    """Return every create a crash stopped before publication, oldest first."""
    storage_root = effective_storage_root(root)
    transaction_ids = _journaled_transaction_ids(storage_root)
    if not transaction_ids:
        return ()
    custody = profile_custody_port()
    repository = ProfileCustodyTransactionRepository(root=storage_root)
    found: list[AbandonedProfileCreation] = []
    for transaction_id in transaction_ids:
        journal = _unpublished_create_journal(repository, custody, storage_root, transaction_id)
        if journal is None:
            continue
        with unheld_profile_custody_transaction_lock(storage_root, journal.profile_id) as unheld:
            if not unheld:
                continue
            creation = _abandoned(repository, custody, storage_root, transaction_id)
        if creation is not None:
            found.append(creation)
    return tuple(sorted(found, key=lambda creation: (creation.started_at, str(creation.transaction_id))))


def discard_abandoned_profile_creation(creation: AbandonedProfileCreation, root: Path | None = None) -> bool:
    """Remove one abandoned create's stage and journal; report whether it was still abandoned.

    Everything that made it abandoned is checked again under the custody locks,
    taken without waiting, so a create that resumed or was published meanwhile
    is left as it is and reported as not discarded.
    """
    storage_root = effective_storage_root(root)
    custody = profile_custody_port()
    repository = ProfileCustodyTransactionRepository(root=storage_root)
    with unheld_profile_custody_transaction_lock(storage_root, creation.profile_id) as unheld:
        if not unheld:
            return False
        current = _abandoned(repository, custody, storage_root, creation.transaction_id)
        if current is None or current.profile_id != creation.profile_id:
            return False
        custody.remove_abandoned_stage(
            profile_id=current.profile_id, transaction_id=current.transaction_id, root=storage_root
        )
        repository.remove_journal(current.transaction_id)
    return True


def _journaled_transaction_ids(storage_root: Path) -> tuple[UUID, ...]:
    journal_root = storage_root / storage_location(StorageCategory.PROFILE_CUSTODY_TRANSACTION_JOURNAL).relative_path()
    if not os.path.isdir(journal_root):
        return ()
    identifiers: list[UUID] = []
    for name in profile_custody_port().local_record_store().entry_names(journal_root):
        if not name.endswith(_JOURNAL_SUFFIX):
            continue
        try:
            transaction_id = UUID(name.removesuffix(_JOURNAL_SUFFIX))
        except ValueError:
            continue
        if f"{transaction_id}{_JOURNAL_SUFFIX}" == name:
            identifiers.append(transaction_id)
    return tuple(identifiers)


def _unpublished_create_journal(
    repository: ProfileCustodyTransactionRepository,
    custody: ProfileCustodyPort,
    storage_root: Path,
    transaction_id: UUID,
) -> ProfileCustodyTransactionJournal | None:
    """Return the journal of a create that has not reached publication, or ``None``."""
    try:
        journal = repository.load_journal(transaction_id)
    except ProfileCustodyTransactionCorruptError:
        return None
    if journal.operation is not ProfileCustodyTransactionOperation.CREATE:
        return None
    if journal.state not in _UNPUBLISHED_STATES:
        return None
    if repository.load_receipt(transaction_id) is not None:
        return None
    if _capsule_present(custody, storage_root, journal.profile_id):
        return None
    return journal


def _abandoned(
    repository: ProfileCustodyTransactionRepository,
    custody: ProfileCustodyPort,
    storage_root: Path,
    transaction_id: UUID,
) -> AbandonedProfileCreation | None:
    journal = _unpublished_create_journal(repository, custody, storage_root, transaction_id)
    if journal is None:
        return None
    stage = custody.staging_path(profile_id=journal.profile_id, transaction_id=transaction_id, root=storage_root)
    return AbandonedProfileCreation(
        transaction_id=transaction_id,
        profile_id=journal.profile_id,
        started_at=journal.started_at,
        stage=stage if os.path.lexists(stage) else None,
        journal=repository.journal_path(transaction_id),
    )


def _capsule_present(custody: ProfileCustodyPort, storage_root: Path, profile_id: UUID) -> bool:
    """Whether anything stands at the profile's published capsule path, recognised or not."""
    if custody.committed_capsule_path(profile_id, root=storage_root) is not None:
        return True
    capsules_root = storage_root / storage_location(StorageCategory.BUCKETS).relative_path()
    return os.path.lexists(capsules_root / str(profile_id))


__all__ = [
    "AbandonedProfileCreation",
    "abandoned_profile_creations",
    "discard_abandoned_profile_creation",
]
