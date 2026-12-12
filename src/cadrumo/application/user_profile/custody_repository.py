"""Application repository and lock ports for profile custody transactions."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from ...core.paths import effective_storage_root
from ...core.storage_taxonomy import StorageCategory
from ...core.storage_taxonomy_locations import storage_location
from .custody_ports import default_profile_custody_local_record_store
from .custody_record_ports import ProfileCustodyLocalRecordStore
from .custody_transaction_paths import (
    custody_application_receipt_path,
    custody_receipt_root,
    custody_transaction_journal_path,
    custody_transaction_journal_root,
)
from .custody_transactions import (
    CUSTODY_RECEIPT_MAX_BYTES,
    CUSTODY_TRANSACTION_MAX_BYTES,
    CustodyReceiptOwnerValue,
    ProfileCustodyOwnerReceipt,
    ProfileCustodyTransactionConflictError,
    ProfileCustodyTransactionCorruptError,
    ProfileCustodyTransactionJournal,
    ProfileCustodyTransactionReceipt,
    read_profile_custody_record,
)


class ProfileCustodyTransactionRepository:
    """Persist strict current-format transaction journals and owner receipts."""

    def __init__(self, *, root: Path | None = None, adapters: ProfileCustodyLocalRecordStore | None = None) -> None:
        """Initialize the repository with an optional root and local record store."""
        self._storage_root = effective_storage_root(root)
        self._adapters = adapters if adapters is not None else default_profile_custody_local_record_store()
        self._journal_root = custody_transaction_journal_root(self._storage_root)
        self._receipt_root = custody_receipt_root(self._storage_root)

    def journal_path(self, transaction_id: UUID) -> Path:
        """Return the durable path for a transaction journal."""
        return custody_transaction_journal_path(self._storage_root, transaction_id)

    def receipt_path(self, transaction_id: UUID) -> Path:
        """Return the durable path for an application-local receipt."""
        return custody_application_receipt_path(self._storage_root, transaction_id)

    def owner_receipt_path(
        self,
        transaction_id: UUID,
        owner: CustodyReceiptOwnerValue,
    ) -> Path:
        """Return the durable path for an owner-specific receipt."""
        return self._receipt_root / f"{transaction_id}.{owner}.json"

    def create_journal(self, journal: ProfileCustodyTransactionJournal) -> None:
        """Create a transaction journal with exclusive publication."""
        self._ensure_root(self._journal_root, "custody transaction journal")
        path = self.journal_path(journal.transaction_id)
        with self._adapters.lock(self._journal_root / ".repository.lock"):
            self._write_exclusive(path, journal.canonical_json_bytes(), "custody transaction journal")

    def load_journal(self, transaction_id: UUID) -> ProfileCustodyTransactionJournal:
        """Load and validate a transaction journal."""
        path = self.journal_path(transaction_id)
        payload = self._read_bounded(path, CUSTODY_TRANSACTION_MAX_BYTES, "custody transaction journal")
        try:
            journal = ProfileCustodyTransactionJournal.model_validate_json(payload)
        except (ValidationError, ValueError) as exc:
            raise ProfileCustodyTransactionCorruptError("custody transaction journal is invalid") from exc
        if journal.transaction_id != transaction_id or journal.canonical_json_bytes() != payload:
            raise ProfileCustodyTransactionCorruptError(
                "custody transaction journal identity or canonical bytes differ"
            )
        return journal

    def save_journal(self, journal: ProfileCustodyTransactionJournal) -> None:
        """Replace an existing transaction journal with canonical bytes."""
        self._ensure_root(self._journal_root, "custody transaction journal")
        path = self.journal_path(journal.transaction_id)
        with self._adapters.lock(self._journal_root / f".{path.name}.lock"):
            try:
                self._read_bounded(path, CUSTODY_TRANSACTION_MAX_BYTES, "custody transaction journal")
            except ProfileCustodyTransactionConflictError:
                raise ProfileCustodyTransactionConflictError("custody transaction journal is absent") from None
            self._write_replace(path, journal.canonical_json_bytes(), "custody transaction journal")

    def remove_journal(self, transaction_id: UUID) -> None:
        """Remove one transaction journal; the caller has proved nothing it records remains to recover."""
        self._ensure_root(self._journal_root, "custody transaction journal")
        path = self.journal_path(transaction_id)
        with self._adapters.lock(self._journal_root / f".{path.name}.lock"):
            try:
                self._adapters.clear(path)
            except Exception as exc:
                raise ProfileCustodyTransactionCorruptError("custody transaction journal cannot be removed") from exc

    def write_receipt(self, receipt: ProfileCustodyTransactionReceipt) -> ProfileCustodyTransactionReceipt:
        """Write or confirm an application-local receipt."""
        self._ensure_root(self._receipt_root, "custody receipt")
        path = self.receipt_path(receipt.transaction_id)
        payload = receipt.canonical_json_bytes()
        with self._adapters.lock(self._receipt_root / f".{path.name}.lock"):
            try:
                existing = self._read_bounded(path, CUSTODY_RECEIPT_MAX_BYTES, "custody receipt")
            except ProfileCustodyTransactionConflictError:
                self._write_exclusive(path, payload, "custody receipt")
            else:
                if existing != payload:
                    raise ProfileCustodyTransactionConflictError("custody receipt identity has different durable bytes")
            return receipt
        return receipt

    def load_receipt(self, transaction_id: UUID) -> ProfileCustodyTransactionReceipt | None:
        """Load and validate an application-local receipt, if present."""
        path = self.receipt_path(transaction_id)
        try:
            payload = self._read_bounded(path, CUSTODY_RECEIPT_MAX_BYTES, "custody receipt")
        except ProfileCustodyTransactionConflictError:
            return None
        try:
            receipt = ProfileCustodyTransactionReceipt.model_validate_json(payload)
        except (ValidationError, ValueError) as exc:
            raise ProfileCustodyTransactionCorruptError("custody receipt is invalid") from exc
        if receipt.transaction_id != transaction_id or receipt.canonical_json_bytes() != payload:
            raise ProfileCustodyTransactionCorruptError("custody receipt identity or canonical bytes differ")
        return receipt

    def write_owner_receipt(self, receipt: ProfileCustodyOwnerReceipt) -> ProfileCustodyOwnerReceipt:
        """Write or confirm an owner-specific receipt."""
        self._ensure_root(self._receipt_root, "custody owner receipt")
        path = self.owner_receipt_path(receipt.transaction_id, receipt.owner)
        payload = receipt.canonical_json_bytes()
        with self._adapters.lock(self._receipt_root / f".{path.name}.lock"):
            try:
                existing = self._read_bounded(path, CUSTODY_RECEIPT_MAX_BYTES, "custody owner receipt")
            except ProfileCustodyTransactionConflictError:
                self._write_exclusive(path, payload, "custody owner receipt")
            else:
                if existing != payload:
                    raise ProfileCustodyTransactionConflictError(
                        "custody owner receipt identity has different durable bytes"
                    )
            return receipt
        return receipt

    def load_owner_receipt(
        self,
        transaction_id: UUID,
        owner: CustodyReceiptOwnerValue,
    ) -> ProfileCustodyOwnerReceipt | None:
        """Load and validate an owner-specific receipt, if present."""
        path = self.owner_receipt_path(transaction_id, owner)
        try:
            receipt = ProfileCustodyOwnerReceipt.model_validate_json(
                self._read_bounded(path, CUSTODY_RECEIPT_MAX_BYTES, "custody owner receipt")
            )
        except ProfileCustodyTransactionConflictError:
            return None
        except ValidationError as exc:
            raise ProfileCustodyTransactionCorruptError("custody owner receipt is invalid") from exc
        if receipt.transaction_id != transaction_id or receipt.owner != owner:
            raise ProfileCustodyTransactionCorruptError("custody owner receipt identity differs from its path")
        return receipt

    def _ensure_root(self, root: Path, subject: str) -> None:
        try:
            self._adapters.ensure_directory(root)
        except Exception as exc:
            raise ProfileCustodyTransactionCorruptError(f"{subject} root cannot be anchored") from exc

    @staticmethod
    def _read_bounded(path: Path, maximum_bytes: int, subject: str) -> bytes:
        return read_profile_custody_record(path, maximum_bytes=maximum_bytes, subject=subject)

    def _write_exclusive(self, path: Path, payload: bytes, subject: str) -> None:
        try:
            self._adapters.write(path, payload, publish_once=True)
        except Exception as exc:
            raise ProfileCustodyTransactionCorruptError(f"{subject} cannot be exclusively created") from exc

    def _write_replace(self, path: Path, payload: bytes, subject: str) -> None:
        try:
            self._adapters.write(path, payload, publish_once=False)
        except Exception as exc:
            raise ProfileCustodyTransactionCorruptError(f"{subject} cannot be atomically replaced") from exc


@contextmanager
def profile_custody_transaction_lock(root: Path, profile_id: UUID) -> Generator[None]:
    """Acquire root then profile lock, the only accepted custody lock order.

    Custody transactions are GLOBALLY serialised, not per profile. The root
    lock is taken first and held for the whole span, so two transactions for
    DIFFERENT profiles exclude each other exactly as two for the same profile
    do; a long transaction on one profile blocks every other.

    The profile lock therefore never contends under the current call graph --
    it is only ever acquired inside this function, with the root lock already
    held. Removing it fails the lock-order gate and nothing else, which is
    stated here because "there is a per-profile lock" otherwise reads as a
    promise of per-profile concurrency that the root lock does not deliver.
    It stays because the ORDER is the deadlock-safety rule: a future path that
    takes both must take them this way round.
    """
    from .profile_pointer import active_profile_pointer_transaction

    adapters = default_profile_custody_local_record_store()
    storage_root = effective_storage_root(root)
    capsules_root = storage_root / storage_location(StorageCategory.BUCKETS).relative_path()
    # Use the application pointer transaction rather than reacquiring the raw
    # non-reentrant sidecar. A caller may already hold the canonical root lock
    # to bind an inactive-target decision across the complete custody delete.
    with active_profile_pointer_transaction(storage_root):
        try:
            adapters.ensure_directory(capsules_root)
        except Exception as exc:
            raise ProfileCustodyTransactionCorruptError("profile custody lock root cannot be anchored") from exc
        profile_target = capsules_root / _profile_lock_name(profile_id)
        with adapters.lock(profile_target):
            yield


_UNHELD_PROBE_SECONDS = 0.05
"""How long a probe waits for a custody lock before treating it as held by a transaction in progress."""


@contextmanager
def unheld_profile_custody_transaction_lock(root: Path, profile_id: UUID) -> Generator[bool]:
    """Take the root then profile lock only if neither is held now; yield whether both were taken.

    The same locks and order as :func:`profile_custody_transaction_lock`, but a
    held lock is an answer rather than a wait: every custody transaction holds
    both for its whole span, so a held lock means work is in progress that a
    caller deciding to discard state must leave alone.
    """
    adapters = default_profile_custody_local_record_store()
    storage_root = effective_storage_root(root)
    capsules_root = storage_root / storage_location(StorageCategory.BUCKETS).relative_path()
    try:
        adapters.ensure_directory(capsules_root)
    except Exception as exc:
        raise ProfileCustodyTransactionCorruptError("profile custody lock root cannot be anchored") from exc
    with adapters.hold_if_unheld(
        storage_root, capsules_root / _profile_lock_name(profile_id), timeout_seconds=_UNHELD_PROBE_SECONDS
    ) as taken:
        yield taken


_PROFILE_LOCK_PREFIX = ".profile-custody-"
_PROFILE_LOCK_SUFFIX = ".lock"


def _profile_lock_name(profile_id: UUID) -> str:
    return f"{_PROFILE_LOCK_PREFIX}{profile_id}{_PROFILE_LOCK_SUFFIX}"


def _locked_profile_id(name: str) -> UUID | None:
    """Return the profile a per-profile lock leaf names, or ``None`` for any other entry."""
    if not name.startswith(_PROFILE_LOCK_PREFIX) or not name.endswith(_PROFILE_LOCK_SUFFIX):
        return None
    text = name[len(_PROFILE_LOCK_PREFIX) : -len(_PROFILE_LOCK_SUFFIX)]
    try:
        profile_id = UUID(text)
    except ValueError:
        return None
    return profile_id if _profile_lock_name(profile_id) == name else None


def sweep_released_profile_custody_locks(root: Path) -> tuple[UUID, ...]:
    """Remove per-profile lock leaves whose profile has no capsule; return the profiles cleared.

    A lock leaf is created on first use and outlives its profile, so without
    this every profile ever created leaves one behind.  The sweep holds the
    custody root lock, under which every profile lock is taken, so no lock it
    examines can be acquired meanwhile; a leaf held anyway is left in place.
    A leaf whose profile still has a capsule entry is never examined.  A
    removed leaf is recreated by its next acquisition, for example when a
    restore brings the same profile UUID back.
    """
    adapters = default_profile_custody_local_record_store()
    storage_root = effective_storage_root(root)
    capsules_root = storage_root / storage_location(StorageCategory.BUCKETS).relative_path()
    from .profile_pointer import active_profile_pointer_transaction

    cleared: list[UUID] = []
    with active_profile_pointer_transaction(storage_root):
        names = adapters.entry_names(capsules_root)
        for name in sorted(names):
            profile_id = _locked_profile_id(name)
            if profile_id is None or str(profile_id) in names:
                continue
            if adapters.clear_unheld_lock(capsules_root / name):
                cleared.append(profile_id)
    return tuple(cleared)


__all__ = [
    "ProfileCustodyTransactionRepository",
    "profile_custody_transaction_lock",
    "sweep_released_profile_custody_locks",
]
