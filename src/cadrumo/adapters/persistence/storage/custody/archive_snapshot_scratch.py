"""Private directories under the storage root's temporary location for plaintext profile snapshots.

A snapshot of a profile database is decrypted profile data, so it is written
under the storage root, never in process temp, and nothing may outlive the
export that made it. A crashed export cannot clean up after itself, so the next
snapshot removes what an earlier one left.

Each directory has a hold file beside it (``<directory>.held``). The hold is
created and locked before its directory exists and released only after the
directory is gone, and both steps run under one creation lock the removal takes
as well. So a directory whose hold is missing, or whose hold can be locked,
belongs to no running export: its process ended before removing it.

The runtime also sweeps once at boot (:func:`sweep_abandoned_archive_snapshots`),
so a crash's snapshot does not wait for the next export of that profile.
"""

from __future__ import annotations

import os
import secrets
import shutil
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from .....core.errors.hierarchy import InternalInvariantError
from .....core.link_safety import is_link_like
from .....core.locks import exclusive_file_lock, release_lock, try_lock
from .....core.logging import get_logger
from .....core.storage_environment import ensure_storage_root
from .....core.storage_taxonomy import StorageCategory
from .....core.storage_taxonomy_locations import storage_location

log = get_logger(__name__)

_DIRECTORY_PREFIX: Final[str] = "cadrumo-archive-"
_HOLD_SUFFIX: Final[str] = ".held"
#: Serializes creating and releasing holds against removal; outside the directory prefix, so never swept.
_CREATION_LOCK_NAME: Final[str] = "archive-snapshot-holds"
_PRIVATE_DIRECTORY_MODE: Final[int] = 0o700
_PRIVATE_FILE_MODE: Final[int] = 0o600
_NO_INHERIT: Final[int] = os.O_NOINHERIT if sys.platform == "win32" else os.O_CLOEXEC


@contextmanager
def archive_snapshot_directory(storage_root: Path) -> Generator[Path]:
    """Yield a new private directory under ``storage_root``'s temporary location, removing it and any abandoned one."""
    temporary_root = ensure_storage_root(_temporary_root(storage_root))
    with exclusive_file_lock(temporary_root / _CREATION_LOCK_NAME):
        _remove_abandoned_snapshots(temporary_root)
        hold, directory = _hold_new_directory(temporary_root)
    try:
        try:
            yield directory
        finally:
            shutil.rmtree(directory)
    finally:
        with exclusive_file_lock(temporary_root / _CREATION_LOCK_NAME):
            release_lock(hold)
            os.close(hold)
            _hold_path(directory).unlink(missing_ok=True)


def sweep_abandoned_archive_snapshots(storage_root: Path) -> int:
    """Remove every snapshot directory under ``storage_root``'s temporary location that no running export holds.

    Returns how many were removed. A root without a temporary location is left as it is: nothing is created.
    """
    temporary_root = _temporary_root(storage_root)
    if not temporary_root.exists() and not is_link_like(temporary_root):
        return 0
    ensure_storage_root(temporary_root)
    with exclusive_file_lock(temporary_root / _CREATION_LOCK_NAME):
        return _remove_abandoned_snapshots(temporary_root)


def _temporary_root(storage_root: Path) -> Path:
    """The storage root's temporary location, where snapshots are written and swept."""
    return storage_root / storage_location(StorageCategory.TEMPORARY_FILES).relative_path()


def _hold_path(directory: Path) -> Path:
    return directory.with_name(directory.name + _HOLD_SUFFIX)


def _hold_new_directory(temporary_root: Path) -> tuple[int, Path]:
    while True:
        directory = temporary_root / f"{_DIRECTORY_PREFIX}{secrets.token_hex(8)}"
        try:
            hold = os.open(_hold_path(directory), os.O_RDWR | os.O_CREAT | os.O_EXCL | _NO_INHERIT, _PRIVATE_FILE_MODE)
        except FileExistsError:
            continue
        break
    try:
        if not try_lock(hold):
            raise InternalInvariantError("a freshly created archive snapshot hold is already locked")
        directory.mkdir(mode=_PRIVATE_DIRECTORY_MODE)
    except BaseException:
        os.close(hold)
        _hold_path(directory).unlink(missing_ok=True)
        raise
    return hold, directory


def _remove_abandoned_snapshots(temporary_root: Path) -> int:
    """Remove each snapshot directory, and each hold, that no running export holds; return how many directories.

    Only a real directory that resolves to a direct child of ``temporary_root`` is removed; a link is left alone.
    """
    resolved_root = temporary_root.resolve(strict=True)
    removed = 0
    for entry in temporary_root.glob(f"{_DIRECTORY_PREFIX}*"):
        directory = entry.with_name(entry.name.removesuffix(_HOLD_SUFFIX))
        if entry != directory and directory.exists():
            continue  # the directory's own entry decides for both
        try:
            if _is_held(_hold_path(directory)):
                continue
            if directory.is_dir() and not is_link_like(directory):
                if directory.resolve(strict=True).parent != resolved_root:
                    continue
                shutil.rmtree(directory)
                removed += 1
            _hold_path(directory).unlink(missing_ok=True)
        except OSError as error:
            # The next sweep tries again; an export is not refused for an earlier one's leftover. The
            # error names a path under the storage root, so only its type is logged.
            log.warning("archive snapshot: could not remove an abandoned snapshot directory (%s)", type(error).__name__)
    return removed


def _is_held(hold: Path) -> bool:
    try:
        descriptor = os.open(hold, os.O_RDWR | _NO_INHERIT)
    except FileNotFoundError:
        return False
    try:
        if not try_lock(descriptor):
            return True
        release_lock(descriptor)
        return False
    finally:
        os.close(descriptor)
