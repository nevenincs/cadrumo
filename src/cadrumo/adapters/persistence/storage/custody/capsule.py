"""Immutable current-format capsule marker and one-rename publication seam."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import UUID

from .....core.hashing import prefixed_digest
from .....core.link_safety import is_link_like
from .....core.paths import effective_storage_root
from .....core.profile_publication import ProfilePublicationKindValue
from .....core.storage_taxonomy import StorageCategory
from .....core.storage_taxonomy_locations import storage_location
from .capsule_data import (
    read_password_envelope,
    read_password_envelope_fd,
    read_sentinel,
    read_sentinel_fd,
    replace_capsule_file,
    snapshot_archive_database,
    validate_data_file_inventory,
    write_data_files,
    write_posix_data_files,
)
from .capsule_discovery import (
    AnchoredCurrentCapsuleCommit,
    anchored_current_capsule_commits,
    refuse_retired_profile_custody_paths,
)
from .capsule_filesystem import (
    fence_published_capsule,
    fsync_directory,
    fsync_windows_published_commit,
    remove_posix_staging_if_same,
    remove_posix_tree,
    remove_windows_unpublished_staging,
    rename_directory_noreplace,
    rename_windows_directory_by_handle,
    windows_stage_snapshot,
)
from .capsule_records import (
    PROFILE_CUSTODY_COMMIT_MAX_BYTES,
    PROFILE_CUSTODY_COMMIT_SCHEMA_VERSION,
    PROFILE_CUSTODY_DELETION_FILENAME,
    PROFILE_CUSTODY_LABEL_FILENAME,
    PROFILE_CUSTODY_LABEL_MAX_BYTES,
    PROFILE_CUSTODY_LAYOUT_VERSION,
    ProfileCustodyCapsuleLabel,
    ProfileCustodyCommit,
    ProfileCustodyDeletionMarker,
    ProfileCustodyPasswordMaterial,
    parse_profile_custody_capsule_label,
    parse_profile_custody_commit,
    parse_profile_custody_deletion_marker,
    validate_publication_identity,
)
from .errors import (
    ProfileArchiveCustodyFailure,
    ProfileCustodyCapsuleUnfencedError,
    ProfileCustodyConcurrentCapsuleChangeError,
    ProfileCustodyRecordError,
)
from .filesystem import (
    lexists,
    posix_child_exists,
    read_regular_file,
    read_regular_file_fd,
)
from .filesystem_primitives import (
    PROFILE_CUSTODY_COMMIT_FILENAME,
    ProfileCustodyPasswordReadOperation,
    anchor_directory,
    ensure_real_directory,
    posix_directory_fd,
    posix_mkdir_child_directory,
    posix_open_child_directory,
    rename_noreplace_at,
    shared_directory_anchors,
    write_exclusive_fsynced,
    write_exclusive_fsynced_fd,
)
from .inventory import (
    ProfileCustodyInventory,
    inventory_profile_custody_capsule,
)
from .paths import profile_custody_path
from .records import (
    PROFILE_CUSTODY_ENVELOPE_FILENAME,
    PROFILE_CUSTODY_ENVELOPE_MAX_BYTES,
    ProfileCustodyEnvelope,
    parse_profile_custody_envelope,
)
from .recovery import (
    PROFILE_CUSTODY_RECOVERY_FILENAME,
    PROFILE_CUSTODY_RECOVERY_MAX_BYTES,
    ProfileCustodyRecoveryEnvelope,
    parse_profile_custody_recovery_envelope,
)
from .sentinel import PROFILE_CUSTODY_SENTINEL_FILENAME, write_profile_custody_sentinel
from .sentinel_contract import ProfileCustodySentinelRecord

if TYPE_CHECKING:
    from typing import BinaryIO

    from .....core.config import Settings


@dataclass(frozen=True, slots=True)
class ProfileCustodyCapsuleSummaryWitness:
    """One coherent, read-only observation of a committed capsule summary.

    Both records have already passed their canonical current-format and digest
    validation.  The constructor additionally binds their identities together,
    so callers cannot accidentally combine a commit observation with another
    capsule's label provenance.
    """

    capsule_path: Path
    commit: ProfileCustodyCommit
    label: ProfileCustodyCapsuleLabel
    publication_unconfirmed: bool = False
    """The capsule is published but no durability fence has yet succeeded for it."""

    def __post_init__(self) -> None:
        """Refuse a witness pairing a commit and a label from different capsules.

        This is the identity binding the class docstring promises: each
        record already validated itself independently, so this is the ONE
        place that confirms the two independently-valid records actually
        describe the SAME capsule rather than two unrelated ones handed to
        the constructor together by mistake.
        """
        if self.commit.profile_id != self.label.profile_id:
            raise ProfileCustodyRecordError("profile capsule summary records name different UUIDs")

    @property
    def profile_id(self) -> UUID:
        """Return the UUID proven independently by both summary records."""
        return self.commit.profile_id


def inventory_committed_profile_custody_capsule(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyInventory:
    """Return a bounded regular-file inventory without following any capsule link."""
    capsule_path = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule_path is None:
        raise ProfileCustodyRecordError("profile capsule is not committed")
    return inventory_profile_custody_capsule(profile_id, capsule_path)


def write_profile_custody_deletion_marker(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    inventory_digest: str,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyDeletionMarker:
    """Exclusively bind a prepared local deletion to its committed capsule."""
    capsule = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule is None:
        raise ProfileCustodyRecordError("profile capsule is not committed")
    marker = ProfileCustodyDeletionMarker.create(
        profile_id=profile_id,
        transaction_id=transaction_id,
        inventory_digest=inventory_digest,
    )
    marker_path = capsule / PROFILE_CUSTODY_DELETION_FILENAME
    if os.path.lexists(marker_path):
        raise ProfileCustodyRecordError("profile capsule already carries a deletion marker")
    write_exclusive_fsynced(marker_path, marker.canonical_json_bytes())
    fsync_directory(capsule)
    return marker


def verify_profile_custody_deletion_tombstone(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    inventory_digest: str,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Return only the exact transaction-owned tombstone proven safe to remove."""
    source = profile_custody_path(
        profile_id,
        StorageCategory.PROFILE_CAPSULE_COMMIT,
        settings=settings,
        root=root,
    ).parent
    tombstone = profile_custody_deletion_path(
        profile_id=profile_id,
        transaction_id=transaction_id,
        settings=settings,
        root=root,
    )
    source_exists = os.path.lexists(source)
    tombstone_exists = os.path.lexists(tombstone)
    if source_exists or not tombstone_exists:
        raise ProfileCustodyRecordError("profile deletion tombstone state is ambiguous")
    if is_link_like(tombstone) or not tombstone.is_dir():
        raise ProfileCustodyRecordError("profile deletion tombstone is unsafe")
    marker_path = tombstone / PROFILE_CUSTODY_DELETION_FILENAME
    marker = parse_profile_custody_deletion_marker(
        read_regular_file(marker_path, maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES)
    )
    if (
        marker.profile_id != profile_id
        or marker.transaction_id != transaction_id
        or marker.inventory_digest != inventory_digest
    ):
        raise ProfileCustodyRecordError("profile deletion tombstone marker does not bind this transaction")
    inventory = inventory_profile_custody_capsule(profile_id, tombstone, ignore_deletion_marker=True)
    if inventory.digest != inventory_digest:
        raise ProfileCustodyRecordError("profile deletion tombstone inventory differs from its prepared transaction")
    return tombstone


def verify_profile_custody_deletion_marker(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    inventory_digest: str,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Verify the prepared deletion marker while the capsule retains its UUID name."""
    capsule = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule is None:
        raise ProfileCustodyRecordError("profile capsule is not committed")
    marker = parse_profile_custody_deletion_marker(
        read_regular_file(capsule / PROFILE_CUSTODY_DELETION_FILENAME, maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES)
    )
    if (
        marker.profile_id != profile_id
        or marker.transaction_id != transaction_id
        or marker.inventory_digest != inventory_digest
    ):
        raise ProfileCustodyRecordError("profile deletion marker does not bind this transaction")
    inventory = inventory_profile_custody_capsule(profile_id, capsule, ignore_deletion_marker=True)
    if inventory.digest != inventory_digest:
        raise ProfileCustodyRecordError("profile deletion marker inventory differs from its prepared transaction")
    return capsule


def profile_custody_deletion_path(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Return the only transaction-owned tombstone path for one local deletion."""
    destination = profile_custody_path(
        profile_id,
        StorageCategory.PROFILE_CAPSULE_COMMIT,
        settings=settings,
        root=root,
    ).parent
    return destination.parent / f".{profile_id}.deleting-{transaction_id}"


def release_bucket_file_handles(profile_id: UUID) -> None:
    """Release this bucket's cached SQLite handles before destroying its directory.

    A capsule directory holds the profile's own database, and an engine cached
    for that bucket keeps the file open. Windows refuses to rename or remove a
    directory whose files are open, so a reset running in a process that has
    touched the profile fails at the rename with an opaque OS error rather than
    completing.

    Called here rather than left to callers because the two functions below ARE
    the destruction path: putting it at the boundary means no caller can forget,
    and there is nothing to forget on the platforms that would have tolerated
    the open handle.

    Disposal is idempotent and bucket-scoped: engines cached for other buckets
    and for explicit database URLs are untouched, and disposing when nothing is
    cached does nothing. It is safe to call on both steps because a handle can
    be re-opened between the rename and the removal.

    The import is deferred to keep this module's import graph free of the SQL
    engine, mirroring the only other disposal owner, ``BucketSession.close``.
    """
    from ..sql.engine import dispose_engines_for_bucket

    dispose_engines_for_bucket(str(profile_id))


def rename_profile_custody_capsule_for_deletion(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Atomically move one committed capsule to its unique deleting tombstone."""
    source = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if source is None:
        raise ProfileCustodyRecordError("profile capsule is not committed")
    release_bucket_file_handles(profile_id)
    destination = profile_custody_deletion_path(
        profile_id=profile_id,
        transaction_id=transaction_id,
        settings=settings,
        root=root,
    )
    if os.name != "nt":
        with posix_directory_fd(source.parent) as parent_fd:
            rename_noreplace_at(
                source_fd=parent_fd,
                source_name=source.name,
                destination_fd=parent_fd,
                destination_name=destination.name,
            )
            os.fsync(parent_fd)
    else:
        with ExitStack() as anchors:
            root_handle = anchor_directory(anchors, source.parent, final_access=0x80000000)
            source_handle = anchor_directory(anchors, source, final_access=0x00010000)
            if root_handle is None or source_handle is None:
                raise ProfileCustodyRecordError("profile deletion rename requires Windows identity anchors")
            rename_windows_directory_by_handle(source_handle, destination, root_handle=root_handle)
            # A deletion tombstone is already a complete committed capsule.  Its
            # durable fence is the existing marker; a no-op MoveFileEx fence is a
            # publication-only operation and fails on some local Windows volumes.
            fsync_windows_published_commit(destination)
    # The capsule is no longer published, so whether its publication was
    # confirmed no longer describes anything.
    _remove_publication_unconfirmed_marker(_publication_unconfirmed_marker(source.parent, profile_id))
    return destination


def remove_profile_custody_deletion_tombstone(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    settings: Settings | None = None,
    root: Path | None = None,
) -> None:
    """Remove only a matching transaction tombstone without following links."""
    release_bucket_file_handles(profile_id)
    _remove_unpublished_custody_directory(
        profile_custody_deletion_path(
            profile_id=profile_id,
            transaction_id=transaction_id,
            settings=settings,
            root=root,
        ),
        subject="profile deletion tombstone",
    )


def remove_profile_custody_abandoned_stage(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    root: Path | None = None,
) -> None:
    """Remove the stage a create left before publishing it, without following links.

    The caller owns the decision that the stage is abandoned; this removes only
    the one journal-addressed stage directory, never a committed capsule.
    """
    _remove_unpublished_custody_directory(
        profile_custody_staging_path(profile_id=profile_id, transaction_id=transaction_id, root=root),
        subject="abandoned profile capsule stage",
    )


def _remove_unpublished_custody_directory(directory: Path, *, subject: str) -> None:
    """Remove one unpublished custody directory beneath its pinned parent; an absent one is already gone."""
    if os.name != "nt":
        with posix_directory_fd(directory.parent) as parent_fd:
            try:
                metadata = os.stat(directory.name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                return
            except OSError as exc:
                raise ProfileCustodyRecordError(f"{subject} cannot be inspected") from exc
            if not stat.S_ISDIR(metadata.st_mode):
                raise ProfileCustodyRecordError(f"{subject} is not a real directory")
            remove_posix_tree(parent_fd, directory.name)
            os.fsync(parent_fd)
        return
    with ExitStack() as anchors:
        anchor_directory(anchors, directory.parent, final_access=0x80000000)
        if not os.path.lexists(directory):
            return
        directory_handle = anchor_directory(anchors, directory, final_access=0x00010000)
        snapshot = windows_stage_snapshot(directory)
        remove_windows_unpublished_staging(
            directory,
            staging_handle=directory_handle,
            snapshot=snapshot,
        )


def stage_profile_custody_capsule(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    publication_kind: ProfilePublicationKindValue,
    password_envelope: ProfileCustodyEnvelope,
    sentinel: ProfileCustodySentinelRecord,
    data_files: Mapping[str, bytes],
    settings: Settings | None = None,
    root: Path | None = None,
    published_at: datetime | None = None,
    stage_initializer: Callable[[Path], None] | None = None,
) -> Path:
    """Build one complete, durable, transaction-named sibling staging capsule.

    The stage stays in place for the transaction owner to verify against its
    journal; :func:`publish_staged_profile_custody_capsule` is the sole rename
    that publishes it.  A stage that could not be completed is removed.
    """
    validate_publication_identity(
        profile_id=profile_id,
        password_envelope=password_envelope,
        sentinel=sentinel,
    )
    validate_data_file_inventory(data_files)
    destination = profile_custody_path(
        profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, settings=settings, root=root
    ).parent
    capsules_root = destination.parent
    ensure_real_directory(capsules_root)
    if os.name != "nt":
        return _stage_profile_custody_capsule_posix(
            capsules_root=capsules_root,
            profile_id=profile_id,
            transaction_id=transaction_id,
            publication_kind=publication_kind,
            password_envelope=password_envelope,
            sentinel=sentinel,
            data_files=data_files,
            published_at=published_at,
            stage_initializer=stage_initializer,
        )
    staging = profile_custody_staging_path(
        profile_id=profile_id,
        transaction_id=transaction_id,
        settings=settings,
        root=root,
    )
    retained_stage = False
    staging_handle: int | None = None
    stage_snapshot: dict[str, tuple[int, int, bool]] | None = None
    with ExitStack() as root_anchors:
        anchor_directory(root_anchors, capsules_root, final_access=0x80000000)
        staging_anchors = ExitStack()
        content_anchors = ExitStack()
        try:
            staging.mkdir(mode=0o700, exist_ok=False)
        except OSError as exc:
            raise ProfileCustodyRecordError("profile capsule staging directory cannot be created") from exc
        try:
            staging_handle = anchor_directory(staging_anchors, staging, final_access=0x80010000)
            custody_root = staging / "custody"
            data_root = staging / "data"
            custody_root.mkdir(mode=0o700)
            data_root.mkdir(mode=0o700)
            anchor_directory(content_anchors, custody_root)
            anchor_directory(content_anchors, data_root)
            write_exclusive_fsynced(
                custody_root / PROFILE_CUSTODY_ENVELOPE_FILENAME, password_envelope.canonical_json_bytes()
            )
            write_profile_custody_sentinel(data_root / PROFILE_CUSTODY_SENTINEL_FILENAME, sentinel)
            write_data_files(data_root, data_files)
            if stage_initializer is not None:
                stage_initializer(staging)
            fsync_directory(custody_root)
            fsync_directory(data_root)
            commit = ProfileCustodyCommit.create(
                profile_id=profile_id,
                transaction_id=transaction_id,
                publication_kind=publication_kind,
                published_at=published_at,
            )
            write_exclusive_fsynced(staging / PROFILE_CUSTODY_COMMIT_FILENAME, commit.canonical_json_bytes())
            fsync_directory(staging)
            stage_snapshot = windows_stage_snapshot(staging)
            retained_stage = True
            return staging
        except OSError as exc:
            raise ProfileCustodyRecordError("profile capsule stage could not be completed") from exc
        finally:
            content_anchors.close()
            try:
                if not retained_stage and staging_handle is not None:
                    remove_windows_unpublished_staging(
                        staging,
                        staging_handle=staging_handle,
                        snapshot=stage_snapshot if stage_snapshot is not None else windows_stage_snapshot(staging),
                    )
            finally:
                staging_anchors.close()


def _stage_profile_custody_capsule_posix(
    *,
    capsules_root: Path,
    profile_id: UUID,
    transaction_id: UUID,
    publication_kind: ProfilePublicationKindValue,
    password_envelope: ProfileCustodyEnvelope,
    sentinel: ProfileCustodySentinelRecord,
    data_files: Mapping[str, bytes],
    published_at: datetime | None,
    stage_initializer: Callable[[Path], None] | None,
) -> Path:
    """Stage through descriptor-relative POSIX operations only."""
    staging_name = f".{profile_id}.staging-{transaction_id}"
    with posix_directory_fd(capsules_root) as root_fd:
        try:
            os.mkdir(staging_name, mode=0o700, dir_fd=root_fd)
        except FileExistsError as exc:
            raise ProfileCustodyRecordError("profile capsule staging directory already exists") from exc
        except OSError as exc:
            raise ProfileCustodyRecordError("profile capsule staging directory cannot be created") from exc
        stage_fd = posix_open_child_directory(root_fd, staging_name)
        stage_identity = os.fstat(stage_fd)
        retained_stage = False
        try:
            custody_fd = posix_mkdir_child_directory(stage_fd, "custody")
            data_fd = posix_mkdir_child_directory(stage_fd, "data")
            try:
                write_exclusive_fsynced_fd(
                    custody_fd, PROFILE_CUSTODY_ENVELOPE_FILENAME, password_envelope.canonical_json_bytes()
                )
                write_exclusive_fsynced_fd(data_fd, PROFILE_CUSTODY_SENTINEL_FILENAME, sentinel.canonical_json_bytes())
                write_posix_data_files(data_fd, data_files)
                if stage_initializer is not None:
                    stage_initializer(capsules_root / staging_name)
                os.fsync(custody_fd)
                os.fsync(data_fd)
            finally:
                os.close(custody_fd)
                os.close(data_fd)
            commit = ProfileCustodyCommit.create(
                profile_id=profile_id,
                transaction_id=transaction_id,
                publication_kind=publication_kind,
                published_at=published_at,
            )
            write_exclusive_fsynced_fd(stage_fd, PROFILE_CUSTODY_COMMIT_FILENAME, commit.canonical_json_bytes())
            os.fsync(stage_fd)
            retained_stage = True
            return capsules_root / staging_name
        except OSError as exc:
            raise ProfileCustodyRecordError("profile capsule stage could not be completed") from exc
        finally:
            os.close(stage_fd)
            if not retained_stage:
                remove_posix_staging_if_same(root_fd, staging_name, stage_identity)


def inventory_staged_profile_custody_capsule(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyInventory:
    """Inventory only the canonical stage owned by a create transaction."""
    stage = profile_custody_staging_path(profile_id=profile_id, transaction_id=transaction_id, settings=settings)
    if root is not None:
        destination = profile_custody_path(profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, root=root).parent
        stage = destination.parent / stage.name
    if not os.path.lexists(stage) or is_link_like(stage) or not stage.is_dir():
        raise ProfileCustodyRecordError("profile custody transaction stage is absent or unsafe")
    commit = parse_profile_custody_commit(
        read_regular_file(stage / PROFILE_CUSTODY_COMMIT_FILENAME, maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES)
    )
    if commit.profile_id != profile_id or commit.transaction_id != transaction_id:
        raise ProfileCustodyRecordError("profile custody transaction stage has another transaction identity")
    return inventory_profile_custody_capsule(profile_id, stage)


def publish_staged_profile_custody_capsule(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Perform the sole no-replace rename for an already verified stage."""
    destination = profile_custody_path(
        profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, settings=settings, root=root
    ).parent
    stage = destination.parent / f".{profile_id}.staging-{transaction_id}"
    _ = inventory_staged_profile_custody_capsule(
        profile_id=profile_id, transaction_id=transaction_id, settings=settings, root=root
    )
    if os.name != "nt":
        with posix_directory_fd(destination.parent) as parent_fd:
            rename_noreplace_at(
                source_fd=parent_fd, source_name=stage.name, destination_fd=parent_fd, destination_name=destination.name
            )
    else:
        with ExitStack() as anchors:
            root_handle = anchor_directory(anchors, destination.parent, final_access=0x80000000)
            stage_handle = anchor_directory(anchors, stage, final_access=0x00010000)
            if root_handle is None or stage_handle is None:
                raise ProfileCustodyRecordError("profile custody staged publication requires Windows identity anchors")
            rename_directory_noreplace(stage, destination, root_handle=root_handle, staging_handle=stage_handle)
    _fence_publication(destination, profile_id=profile_id)
    return destination


def refence_published_profile_custody_capsule(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Repeat the durability fence of a committed capsule whose publication fence failed.

    The capsule is complete at its final name; only the confirmation that its
    rename reached the disk is missing.  Fencing again is idempotent, so a
    caller retries it on each access until it succeeds, and never removes the
    capsule because it failed.
    """
    destination = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if destination is None:
        raise ProfileCustodyRecordError("profile capsule is not committed")
    _fence_publication(destination, profile_id=profile_id)
    return destination


def profile_custody_publication_unconfirmed(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> bool:
    """Whether a committed capsule's publication still lacks a successful durability fence.

    A pure read of one sibling marker beside the capsules: it never fences,
    writes or repairs anything, so a listing may ask it.
    """
    capsule = profile_custody_path(profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, settings=settings, root=root)
    return os.path.lexists(_publication_unconfirmed_marker(capsule.parent.parent, profile_id))


def _publication_unconfirmed_marker(capsules_root: Path, profile_id: UUID) -> Path:
    """Name the marker beside the capsules; discovery ignores every non-UUID name."""
    return capsules_root / f".{profile_id}.publication-unconfirmed"


def _fence_publication(destination: Path, *, profile_id: UUID) -> None:
    """Fence a published capsule, keeping its unconfirmed marker exactly while the fence fails."""
    marker = _publication_unconfirmed_marker(destination.parent, profile_id)
    try:
        fence_published_capsule(destination)
    except ProfileCustodyRecordError as exc:
        if not os.path.lexists(marker):
            try:
                write_exclusive_fsynced(marker, _PUBLICATION_UNCONFIRMED_MARKER_BYTES)
            except ProfileCustodyRecordError as marker_exc:
                raise _unfenced_publication() from marker_exc
        raise _unfenced_publication() from exc
    _remove_publication_unconfirmed_marker(marker)


def _remove_publication_unconfirmed_marker(marker: Path) -> None:
    if not os.path.lexists(marker):
        return
    if is_link_like(marker) or not marker.is_file():
        raise ProfileCustodyRecordError("profile capsule publication marker is not a regular file")
    try:
        marker.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ProfileCustodyRecordError("profile capsule publication marker cannot be removed") from exc


_PUBLICATION_UNCONFIRMED_MARKER_BYTES = b"publication durability unconfirmed\n"


def _unfenced_publication() -> ProfileCustodyCapsuleUnfencedError:
    return ProfileCustodyCapsuleUnfencedError("profile capsule was published but its durability fence failed")


def recognize_current_profile_capsule(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
    _trace: list[ProfileCustodyPasswordReadOperation] | None = None,
) -> Path | None:
    """Recognize an exact UUID capsule through its marker and nothing else."""
    marker_path = profile_custody_path(
        profile_id,
        StorageCategory.PROFILE_CAPSULE_COMMIT,
        settings=settings,
        root=root,
    )
    capsule_path = marker_path.parent
    if not lexists(capsule_path, trace=_trace):
        return None
    if os.name != "nt":
        with posix_directory_fd(capsule_path) as capsule_fd:
            if not posix_child_exists(capsule_fd, marker_path.name, trace=_trace, display_path=marker_path):
                return None
            commit = parse_profile_custody_commit(
                read_regular_file_fd(
                    capsule_fd,
                    marker_path.name,
                    display_path=marker_path,
                    maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES,
                    trace=_trace,
                )
            )
        if commit.profile_id != profile_id:
            raise ProfileCustodyRecordError("profile capsule commit UUID does not match its directory")
        return capsule_path
    with ExitStack() as anchors:
        anchor_directory(anchors, capsule_path)
        if not lexists(marker_path, trace=_trace):
            return None
        commit = parse_profile_custody_commit(
            read_regular_file(marker_path, maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES, trace=_trace)
        )
    if commit.profile_id != profile_id:
        raise ProfileCustodyRecordError("profile capsule commit UUID does not match its directory")
    return capsule_path


def list_current_profile_custody_capsule_ids(
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> tuple[UUID, ...]:
    """Project only UUIDs from current-marker observations.

    A directory name is merely a candidate: it becomes visible only after the
    exact current-format commit has been opened and bound back to that UUID.
    Staging directories, deletion tombstones, retired buckets, links and
    malformed names therefore never enter the lifecycle surface.  The summary
    inventory below consumes the same observations when label provenance is
    also required.
    """
    return tuple(observation.profile_id for observation in _current_capsule_commits(settings=settings, root=root))


def list_current_profile_custody_capsule_summary_witnesses(
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> tuple[ProfileCustodyCapsuleSummaryWitness, ...]:
    """Observe each current capsule's commit and UUID-bound label exactly once.

    Discovery retains the bounded, anchored commit parse it performed instead of
    handing this reader a UUID that would require opening that marker again.
    The remaining read is only the label provenance required for the summary;
    no custody, recovery, session, encrypted-fact, or label-head authority is
    entered here.
    """
    return tuple(
        _summary_witness_from_anchored_commit(observation)
        for observation in _current_capsule_commits(settings=settings, root=root, include_label=True)
    )


def _summary_witness_from_anchored_commit(
    observation: AnchoredCurrentCapsuleCommit,
) -> ProfileCustodyCapsuleSummaryWitness:
    """Build the summary witness from bytes the discovery anchor already observed."""
    if not observation.label_requested:
        raise ProfileCustodyRecordError("summary discovery omitted the required label provenance")
    if observation.label_payload is None:
        raise ProfileCustodyConcurrentCapsuleChangeError(
            "profile capsule label vanished between its marker parse and its label read"
        )
    try:
        label = parse_profile_custody_capsule_label(observation.label_payload)
    except (ProfileCustodyRecordError, ValueError, TypeError) as exc:
        raise ProfileCustodyRecordError("profile capsule summary witness is invalid") from exc
    if label.profile_id != observation.profile_id:
        raise ProfileCustodyRecordError("profile capsule label UUID differs from its committed capsule")
    return ProfileCustodyCapsuleSummaryWitness(
        capsule_path=observation.capsule_path,
        commit=cast(ProfileCustodyCommit, observation.commit),
        label=label,
        publication_unconfirmed=os.path.lexists(
            _publication_unconfirmed_marker(observation.capsule_path.parent, observation.profile_id)
        ),
    )


def _current_capsule_commits(
    *,
    settings: Settings | None = None,
    root: Path | None = None,
    include_label: bool = False,
) -> tuple[AnchoredCurrentCapsuleCommit, ...]:
    """Return current observations after the one retired-layout refusal."""
    storage_root = effective_storage_root(root, settings=settings)
    capsules_root = storage_root / storage_location(StorageCategory.BUCKETS).relative_path()
    keystore_root = storage_root / storage_location(StorageCategory.BUCKET_KEYSTORE).relative_path()
    # The refusal precedes the empty-store shortcut deliberately: retired key
    # material lives outside the buckets tree, so a store whose buckets root is
    # absent can still be a retired store, and returning "no profiles" for it
    # would route the operator to enrol beside key material nothing can read.
    with shared_directory_anchors(), ExitStack() as shared_chain:
        # Hold the storage root's chain for the whole observation, read-anchored
        # because it is the final component of this anchor, so the retired-path
        # scan and the capsule scan reuse it instead of each re-opening it.
        if os.path.lexists(storage_root):
            anchor_directory(shared_chain, storage_root, final_access=0x80000000)
        refuse_retired_profile_custody_paths(capsules_root, keystore_root=keystore_root)
        if not os.path.lexists(capsules_root):
            return ()
        return _anchored_observations(capsules_root, include_label=include_label)


def _anchored_observations(capsules_root: Path, *, include_label: bool) -> tuple[AnchoredCurrentCapsuleCommit, ...]:
    return anchored_current_capsule_commits(
        capsules_root,
        parse_commit=parse_profile_custody_commit,
        commit_filename=PROFILE_CUSTODY_COMMIT_FILENAME,
        maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES,
        label_filename=PROFILE_CUSTODY_LABEL_FILENAME if include_label else None,
        label_maximum_bytes=PROFILE_CUSTODY_LABEL_MAX_BYTES if include_label else None,
    )


def profile_custody_staging_path(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Path:
    """Return the one journal-addressable, permanently undiscoverable stage path."""
    destination = profile_custody_path(
        profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, settings=settings, root=root
    ).parent
    return destination.parent / f".{profile_id}.staging-{transaction_id}"


def load_committed_profile_custody_label_record(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyCapsuleLabel:
    """Load the provenance-authenticated label bound inside one committed capsule.

    The label is staged with the capsule and becomes visible only through the
    same commit proof as password material.  A malformed or rewritten label is
    never silently replaced with an inferred directory or retired-manifest
    value.
    """
    capsule_path = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule_path is None:
        raise ProfileCustodyRecordError("profile capsule is not committed")
    return _load_profile_custody_label_from_verified_capsule(capsule_path, profile_id=profile_id)


def replace_committed_profile_custody_envelope(
    profile_id: UUID,
    payload: bytes,
    *,
    expected_sha256: str,
    settings: Settings | None = None,
    root: Path | None = None,
) -> None:
    """CAS-replace a committed capsule's password envelope, preserving its DEK epoch.

    The write a passphrase rotation makes. Rotation re-wraps the SAME data key
    under a key derived from the new password, so exactly one capsule member
    changes: ``custody/envelope.v1.json``. The caller holds the custody
    transaction lock and supplies the digest of the envelope it authenticated.

    **The DEK sentinel is deliberately not touched.** Its associated data binds
    only ``(profile_id, dek_epoch)``, so an envelope that preserves the epoch
    leaves the committed sentinel -- and an enrolled recovery envelope minted
    against that epoch -- valid. Rewriting the sentinel here would invalidate
    an operator's recovery code for a password change that never touched the
    key it protects.

    That is why the epoch is enforced rather than trusted. A payload carrying a
    different ``dek_epoch`` describes a re-key, not a rotation: it would leave a
    sentinel and recovery envelope silently unopenable while every surface
    still reported success. It is refused here, at the write boundary, so the
    invariant cannot be lost by a caller that forgets it.

    The replacement must also be the committed envelope's direct successor: it
    names the committed envelope's self-digest as ``previous_envelope_digest``
    and carries exactly the next ``password_generation``. The compare-and-swap
    witness only proves the caller saw the current bytes; lineage makes the
    stored envelope itself say what it replaced, so a skipped, repeated or
    rewound generation, or a successor minted against some other envelope,
    never becomes the committed wrapper. Reads do not apply this rule: a
    profile's first envelope, and one written before lineage was recorded,
    has no predecessor and stays openable.

    Args:
        profile_id: The committed capsule's profile UUID.
        payload: Canonical JSON bytes of the re-wrapped envelope.
        expected_sha256: Prefixed digest of the envelope being replaced.
        settings: Optional settings override.
        root: Optional storage-root override.

    Raises:
        ProfileCustodyRecordError: When no committed capsule is recognized, the
            payload is not a valid envelope for this profile, the payload
            changes the DEK epoch, the payload is not the committed
            envelope's direct successor, or the compare-and-swap witness is
            stale.
    """
    capsule_path = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule_path is None:
        raise ProfileCustodyRecordError("profile custody rotation requires a committed capsule")
    custody_path = capsule_path / "custody"
    with ExitStack() as anchors:
        anchor_directory(anchors, capsule_path)
        anchor_directory(anchors, custody_path)
        committed = read_password_envelope(custody_path / PROFILE_CUSTODY_ENVELOPE_FILENAME, trace=[])
        try:
            replacement = parse_profile_custody_envelope(payload)
        except (ProfileCustodyRecordError, ValueError, TypeError) as exc:
            raise ProfileCustodyRecordError("profile custody rotation payload is not a valid envelope") from exc
        if replacement.profile_id != profile_id:
            raise ProfileCustodyRecordError("profile custody rotation envelope names a different profile")
        if replacement.dek_epoch != committed.dek_epoch:
            raise ProfileCustodyRecordError(
                "profile custody rotation envelope changes the DEK epoch; a rotation re-wraps the same "
                "data key, and a new epoch would leave the committed sentinel and an enrolled recovery "
                "envelope unopenable",
            )
        if replacement.previous_envelope_digest != committed.self_digest:
            raise ProfileCustodyRecordError(
                "profile custody rotation envelope does not name the committed envelope as its predecessor",
            )
        if replacement.password_generation != committed.password_generation + 1:
            raise ProfileCustodyRecordError(
                "profile custody rotation envelope does not carry the next password generation",
            )
        replace_capsule_file(
            custody_path,
            PROFILE_CUSTODY_ENVELOPE_FILENAME,
            payload,
            expected_sha256=expected_sha256,
            maximum_bytes=PROFILE_CUSTODY_ENVELOPE_MAX_BYTES,
        )


def install_committed_profile_custody_recovery_envelope(
    profile_id: UUID,
    payload: bytes,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> None:
    """Install a recovery envelope into a committed capsule that has none.

    The write a recovery enrollment makes. It is exclusive: an already-enrolled
    capsule is refused rather than overwritten, so replacing a recovery code
    is an explicit revoke followed by a fresh enrollment, and the caller holds
    the custody transaction lock across both.

    The envelope must name this capsule's profile and its CURRENT DEK epoch.
    The epoch is enforced at the write boundary for the same reason the
    rotation write enforces it: a wrapper over another epoch would report as
    enrolled and never open anything.

    Raises:
        ProfileCustodyRecordError: When no committed capsule is recognized, the
            payload is not a valid recovery envelope for this capsule, or
            recovery is already enrolled.
    """
    capsule_path = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule_path is None:
        raise ProfileCustodyRecordError("profile recovery enrollment requires a committed capsule")
    custody_path = capsule_path / "custody"
    with ExitStack() as anchors:
        anchor_directory(anchors, capsule_path)
        anchor_directory(anchors, custody_path)
        committed = read_password_envelope(custody_path / PROFILE_CUSTODY_ENVELOPE_FILENAME, trace=[])
        try:
            envelope = parse_profile_custody_recovery_envelope(payload)
        except ProfileCustodyRecordError as exc:
            raise ProfileCustodyRecordError("profile recovery enrollment payload is not a valid envelope") from exc
        if envelope.profile_id != profile_id:
            raise ProfileCustodyRecordError("profile recovery envelope names a different profile")
        if envelope.dek_epoch != committed.dek_epoch:
            raise ProfileCustodyRecordError("profile recovery envelope does not wrap the committed DEK epoch")
        target = custody_path / PROFILE_CUSTODY_RECOVERY_FILENAME
        if lexists(target, trace=None):
            raise ProfileCustodyRecordError("profile recovery is already enrolled")
        write_exclusive_fsynced(target, payload)
        fsync_directory(custody_path)


def remove_committed_profile_custody_recovery_envelope(
    profile_id: UUID,
    *,
    expected_sha256: str,
    settings: Settings | None = None,
    root: Path | None = None,
) -> None:
    """Compare-and-remove the recovery envelope of a committed capsule.

    The write a recovery revocation makes. ``expected_sha256`` is the digest
    of the envelope the caller authenticated against; a stale witness refuses
    rather than removing a wrapper a concurrent enrollment just installed.

    Raises:
        ProfileCustodyRecordError: When no committed capsule is recognized,
            recovery is not enrolled, or the witness is stale.
    """
    capsule_path = recognize_current_profile_capsule(profile_id, settings=settings, root=root)
    if capsule_path is None:
        raise ProfileCustodyRecordError("profile recovery revocation requires a committed capsule")
    custody_path = capsule_path / "custody"
    with ExitStack() as anchors:
        anchor_directory(anchors, capsule_path)
        anchor_directory(anchors, custody_path)
        target = custody_path / PROFILE_CUSTODY_RECOVERY_FILENAME
        if not lexists(target, trace=None):
            raise ProfileCustodyRecordError("profile recovery is not enrolled")
        existing = read_regular_file(target, maximum_bytes=PROFILE_CUSTODY_RECOVERY_MAX_BYTES, trace=[])
        if prefixed_digest(existing) != expected_sha256:
            raise ProfileCustodyRecordError("profile recovery compare-and-remove witness is stale")
        try:
            os.unlink(target)
        except OSError as exc:
            raise ProfileCustodyRecordError("profile recovery envelope could not be removed") from exc
        fsync_directory(custody_path)


@dataclass(frozen=True, slots=True)
class ProfileCustodyRecoveryMaterial:
    """The exact recovery-proof read set: password custody plus the enrolled wrapper."""

    capsule_path: Path
    password_envelope: ProfileCustodyEnvelope
    sentinel: ProfileCustodySentinelRecord
    recovery_envelope: ProfileCustodyRecoveryEnvelope


def load_committed_profile_recovery_material(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyRecoveryMaterial:
    """Read the enrolled recovery envelope beside its committed password custody.

    The password material is read first through its own authority, so a
    capsule whose normal custody does not verify never reaches the recovery
    proof. The recovery envelope must then name the same profile and DEK epoch.

    Raises:
        ProfileCustodyRecordError: When the capsule is not committed, recovery
            is not enrolled, or the envelope does not belong to this capsule.
    """
    password = load_committed_profile_password_material(profile_id, settings=settings, root=root)
    custody_path = password.capsule_path / "custody"
    with ExitStack() as anchors:
        anchor_directory(anchors, password.capsule_path)
        anchor_directory(anchors, custody_path)
        target = custody_path / PROFILE_CUSTODY_RECOVERY_FILENAME
        if not lexists(target, trace=None):
            raise ProfileCustodyRecordError("profile recovery is not enrolled")
        envelope = parse_profile_custody_recovery_envelope(
            read_regular_file(target, maximum_bytes=PROFILE_CUSTODY_RECOVERY_MAX_BYTES, trace=[])
        )
    if envelope.profile_id != profile_id or envelope.dek_epoch != password.envelope.dek_epoch:
        raise ProfileCustodyRecordError("profile recovery envelope does not belong to its committed capsule")
    return ProfileCustodyRecoveryMaterial(
        capsule_path=password.capsule_path,
        password_envelope=password.envelope,
        sentinel=password.sentinel,
        recovery_envelope=envelope,
    )


def load_staged_profile_custody_label_record(
    profile_id: UUID,
    transaction_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyCapsuleLabel:
    """Load the provenance-authenticated label from a transaction-owned stage.

    Recovery consumes the same bytes that eventual publication exposes.  The
    inventory proof prevents a journal from binding a label that differs from
    the staged capsule it is about to publish.
    """
    _ = inventory_staged_profile_custody_capsule(
        profile_id=profile_id,
        transaction_id=transaction_id,
        settings=settings,
        root=root,
    )
    stage_path = profile_custody_staging_path(
        profile_id=profile_id,
        transaction_id=transaction_id,
        settings=settings,
        root=root,
    )
    return _load_profile_custody_label_from_verified_capsule(stage_path, profile_id=profile_id)


def _load_profile_custody_label_from_verified_capsule(
    capsule_path: Path,
    *,
    profile_id: UUID,
) -> ProfileCustodyCapsuleLabel:
    """Read the UUID-bound label record after capsule identity verification."""
    label_path = capsule_path / "data" / PROFILE_CUSTODY_LABEL_FILENAME
    if os.name != "nt":
        with posix_directory_fd(capsule_path) as capsule_fd:
            data_fd = posix_open_child_directory(capsule_fd, "data")
            try:
                payload = read_regular_file_fd(
                    data_fd,
                    PROFILE_CUSTODY_LABEL_FILENAME,
                    display_path=label_path,
                    maximum_bytes=PROFILE_CUSTODY_LABEL_MAX_BYTES,
                    trace=[],
                )
            finally:
                os.close(data_fd)
    else:
        with ExitStack() as anchors:
            anchor_directory(anchors, capsule_path)
            anchor_directory(anchors, capsule_path / "data")
            payload = read_regular_file(label_path, maximum_bytes=PROFILE_CUSTODY_LABEL_MAX_BYTES, trace=[])
    try:
        label = parse_profile_custody_capsule_label(payload)
    except (ProfileCustodyRecordError, ValueError, TypeError) as exc:
        raise ProfileCustodyRecordError("profile capsule label is invalid") from exc
    if label.profile_id != profile_id:
        raise ProfileCustodyRecordError("profile capsule label UUID differs from its committed capsule")
    return label


def load_committed_profile_password_material(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> ProfileCustodyPasswordMaterial:
    """Read normal-password authority without resolving the separate recovery path."""
    with _anchored_committed_password_material(profile_id, settings=settings, root=root) as (material, _):
        return material


@contextmanager
def open_committed_profile_archive_database(
    profile_id: UUID,
    *,
    maximum_database_bytes: int,
    root: Path | None = None,
) -> Generator[tuple[ProfileCustodyPasswordMaterial, BinaryIO, int]]:
    """Snapshot the canonical database under the same capsule anchor as its password material."""
    # Only an archive export snapshots; a worker reaching readiness loads this module without that path.
    from .archive_snapshot_scratch import archive_snapshot_directory

    # The snapshot is plaintext profile data, so it stays under the storage root, never in process temp.
    with archive_snapshot_directory(effective_storage_root(root)) as directory:
        target = directory / "snapshot.sqlite"
        material, size = _capture_committed_profile_archive_database(
            profile_id, target=target, maximum_database_bytes=maximum_database_bytes, root=root
        )
        with target.open("rb") as stream:
            yield material, stream, size


def _capture_committed_profile_archive_database(
    profile_id: UUID, *, target: Path, maximum_database_bytes: int, root: Path | None
) -> tuple[ProfileCustodyPasswordMaterial, int]:
    failure = ProfileArchiveCustodyFailure.CAPSULE_RECORD
    try:
        with _anchored_committed_password_material(profile_id, root=root) as (material, capsule_fd):
            failure = ProfileArchiveCustodyFailure.DATABASE_PATH
            relative = storage_location(StorageCategory.BUCKET_DATABASE_FILE).relative_path()
            database_path = material.capsule_path / relative
            db_fd = None if capsule_fd is None else posix_open_child_directory(capsule_fd, relative.parent.name)
            try:
                size = snapshot_archive_database(
                    database_path, target=target, maximum_bytes=maximum_database_bytes, parent_fd=db_fd
                )
            finally:
                if db_fd is not None:
                    os.close(db_fd)
            return material, size
    except ProfileCustodyRecordError as error:
        if error.context is None:
            error.context = failure.context()
        raise


@contextmanager
def _anchored_committed_password_material(
    profile_id: UUID,
    *,
    settings: Settings | None = None,
    root: Path | None = None,
) -> Generator[tuple[ProfileCustodyPasswordMaterial, int | None]]:
    """Keep the verified capsule open through use of its parsed password records."""
    trace: list[ProfileCustodyPasswordReadOperation] = []
    marker_path = profile_custody_path(profile_id, StorageCategory.PROFILE_CAPSULE_COMMIT, settings=settings, root=root)
    capsule_path = marker_path.parent
    if not lexists(capsule_path, trace=trace):
        raise ProfileCustodyRecordError("profile capsule is not committed")
    # Recognize and read under the same retained directory identity. Nothing is
    # cached between checks.
    with shared_directory_anchors(), ExitStack() as anchors:
        capsule_fd: int | None = None
        if os.name != "nt":
            capsule_fd = anchors.enter_context(posix_directory_fd(capsule_path))
            if not posix_child_exists(capsule_fd, marker_path.name, trace=trace, display_path=marker_path):
                raise ProfileCustodyRecordError("profile capsule is not committed")
            commit = parse_profile_custody_commit(
                read_regular_file_fd(
                    capsule_fd,
                    marker_path.name,
                    display_path=marker_path,
                    maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES,
                    trace=trace,
                )
            )
            if commit.profile_id != profile_id:
                raise ProfileCustodyRecordError("profile capsule commit UUID does not match its directory")
            custody_fd = posix_open_child_directory(capsule_fd, "custody")
            anchors.callback(os.close, custody_fd)
            data_fd = posix_open_child_directory(capsule_fd, "data")
            anchors.callback(os.close, data_fd)
            envelope = read_password_envelope_fd(
                custody_fd,
                display_path=capsule_path / "custody" / PROFILE_CUSTODY_ENVELOPE_FILENAME,
                trace=trace,
            )
            sentinel = read_sentinel_fd(
                data_fd,
                display_path=capsule_path / "data" / PROFILE_CUSTODY_SENTINEL_FILENAME,
                trace=trace,
            )
        else:
            anchor_directory(anchors, capsule_path, final_access=0x80000000)
            if not lexists(marker_path, trace=trace):
                raise ProfileCustodyRecordError("profile capsule is not committed")
            commit = parse_profile_custody_commit(
                read_regular_file(marker_path, maximum_bytes=PROFILE_CUSTODY_COMMIT_MAX_BYTES, trace=trace)
            )
            if commit.profile_id != profile_id:
                raise ProfileCustodyRecordError("profile capsule commit UUID does not match its directory")
            anchor_directory(anchors, capsule_path / "custody", final_access=0x80000000)
            anchor_directory(anchors, capsule_path / "data", final_access=0x80000000)
            envelope = read_password_envelope(capsule_path / "custody" / PROFILE_CUSTODY_ENVELOPE_FILENAME, trace=trace)
            sentinel = read_sentinel(capsule_path / "data" / PROFILE_CUSTODY_SENTINEL_FILENAME, trace=trace)
        if envelope.profile_id != profile_id or sentinel.profile_id != profile_id:
            raise ProfileCustodyRecordError("normal password custody identity does not match its committed capsule")
        if sentinel.dek_epoch != envelope.dek_epoch:
            raise ProfileCustodyRecordError("normal password custody DEK epoch does not match its sentinel")
        yield (
            ProfileCustodyPasswordMaterial(
                capsule_path=capsule_path,
                commit=commit,
                envelope=envelope,
                sentinel=sentinel,
                access_trace=tuple(trace),
            ),
            capsule_fd,
        )


__all__ = [
    "PROFILE_CUSTODY_COMMIT_MAX_BYTES",
    "PROFILE_CUSTODY_COMMIT_SCHEMA_VERSION",
    "PROFILE_CUSTODY_DELETION_FILENAME",
    "PROFILE_CUSTODY_LABEL_FILENAME",
    "PROFILE_CUSTODY_LABEL_MAX_BYTES",
    "PROFILE_CUSTODY_LAYOUT_VERSION",
    "ProfileCustodyCapsuleSummaryWitness",
    "ProfileCustodyCommit",
    "ProfileCustodyDeletionMarker",
    "ProfileCustodyPasswordMaterial",
    "ProfileCustodyRecoveryMaterial",
    "install_committed_profile_custody_recovery_envelope",
    "inventory_committed_profile_custody_capsule",
    "list_current_profile_custody_capsule_ids",
    "list_current_profile_custody_capsule_summary_witnesses",
    "load_committed_profile_custody_label_record",
    "load_committed_profile_password_material",
    "load_committed_profile_recovery_material",
    "load_staged_profile_custody_label_record",
    "open_committed_profile_archive_database",
    "parse_profile_custody_commit",
    "profile_custody_deletion_path",
    "profile_custody_publication_unconfirmed",
    "profile_custody_staging_path",
    "recognize_current_profile_capsule",
    "refence_published_profile_custody_capsule",
    "remove_committed_profile_custody_recovery_envelope",
    "remove_profile_custody_abandoned_stage",
    "remove_profile_custody_deletion_tombstone",
    "rename_profile_custody_capsule_for_deletion",
    "stage_profile_custody_capsule",
    "verify_profile_custody_deletion_marker",
    "verify_profile_custody_deletion_tombstone",
    "write_profile_custody_deletion_marker",
]
