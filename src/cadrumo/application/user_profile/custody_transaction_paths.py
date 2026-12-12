"""Where a custody transaction's journal and application-local receipt live.

Path construction alone, so a reader that only checks whether these records
exist, such as the profile listing, does not load the transaction repository
and its journal and receipt models.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from ...core.storage_taxonomy import StorageCategory
from ...core.storage_taxonomy_locations import storage_location


def custody_transaction_journal_root(storage_root: Path) -> Path:
    """Return the directory holding every custody transaction journal under ``storage_root``."""
    return storage_root / storage_location(StorageCategory.PROFILE_CUSTODY_TRANSACTION_JOURNAL).relative_path()


def custody_receipt_root(storage_root: Path) -> Path:
    """Return the directory holding every custody receipt under ``storage_root``."""
    return storage_root / storage_location(StorageCategory.PROFILE_CUSTODY_RECEIPT).relative_path()


def custody_transaction_journal_path(storage_root: Path, transaction_id: UUID) -> Path:
    """Return the durable path of one transaction's journal."""
    return custody_transaction_journal_root(storage_root) / f"{transaction_id}.json"


def custody_application_receipt_path(storage_root: Path, transaction_id: UUID) -> Path:
    """Return the durable path of one transaction's application-local receipt."""
    return custody_receipt_root(storage_root) / f"{transaction_id}.application-local-custody.json"
