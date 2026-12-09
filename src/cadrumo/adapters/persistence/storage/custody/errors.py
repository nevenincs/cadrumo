"""Typed refusals and integrity failures for profile custody."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

from ..errors import SecretStoreError, StorageError


class ProfileCustodyRefusal(StrEnum):
    """Stable refusal reasons exposed by the current custody contract."""

    LEGACY_CUSTODY_DETECTED = "LEGACY_CUSTODY_DETECTED"
    DEK_ROTATION_UNSUPPORTED = "DEK_ROTATION_UNSUPPORTED"
    KDF_RESOURCE_LIMIT = "KDF_RESOURCE_LIMIT"
    KDF_RESOURCE_BUSY = "KDF_RESOURCE_BUSY"
    KDF_SUPERVISION_BUSY = "KDF_SUPERVISION_BUSY"
    KDF_SUPERVISION_UNAVAILABLE = "KDF_SUPERVISION_UNAVAILABLE"
    KDF_TIMEOUT = "KDF_TIMEOUT"


class ProfileCustodyRecoveryGuidance(StrEnum):
    """Closed operator actions accompanying a custody refusal."""

    DESTRUCTIVE_RESET = "DESTRUCTIVE_RESET"
    REENROLL_PROFILE = "REENROLL_PROFILE"


class ProfileArchiveCustodyFailure(StrEnum):
    """Public diagnostic reasons for a sealed backup that refused its source."""

    CAPSULE_RECORD = "capsule_record"
    DATABASE_PATH = "database_path"
    DATABASE_FILE_SIZE = "database_file_size"
    DATABASE_SNAPSHOT_SIZE = "database_snapshot_size"
    DATABASE_SNAPSHOT_INCONSISTENT = "database_snapshot_inconsistent"
    SQLITE_BUSY = "sqlite_busy"
    SQLITE_CANNOT_OPEN = "sqlite_cannot_open"
    SQLITE_CORRUPT = "sqlite_corrupt"
    SQLITE_IO = "sqlite_io"
    SQLITE_NO_MEMORY = "sqlite_no_memory"
    SQLITE_NOT_DATABASE = "sqlite_not_database"
    SQLITE_READONLY = "sqlite_readonly"
    SQLITE_OTHER = "sqlite_other"

    def context(self) -> dict[str, object]:
        """Only the fixed reason crosses the error-detail boundary."""
        return {"archive_custody_failure": self.value}


class ProfileCustodyError(SecretStoreError):
    """Base failure for profile-scoped password custody."""


class ProfileCustodyRecordError(ProfileCustodyError):
    """Raised when a current-format custody record is malformed or altered."""


class ProfileCustodyLockContendedError(ProfileCustodyRecordError):
    """Another live holder retained a custody lock beyond the caller's budget."""


class ProfileCustodyPathAbsentError(ProfileCustodyRecordError):
    """Raised when a directory on a custody path does not exist.

    Absence is not an unsafe component: a path below a missing directory names
    nothing yet. A distinct subclass lets a no-follow existence probe report
    "not there", as a missing ancestor already reads on Windows, while every
    writer that catches :class:`ProfileCustodyRecordError` still refuses.
    """


class ProfileCustodyCapsuleUnfencedError(ProfileCustodyRecordError):
    """The capsule's publishing rename succeeded but its durability fence did not.

    The capsule is already at its final name and complete: the rename either
    moves the whole stage or nothing.  What failed is only the confirmation
    that the rename has reached the disk, so a power loss could still undo it.
    The capsule must therefore be kept, never removed as an unpublished stage,
    and fenced again on a later access.  A subclass of the record error so
    every caller that refuses on a custody record failure still refuses.
    """


class ProfileCustodyConcurrentCapsuleChangeError(ProfileCustodyRecordError):
    """Raised when a capsule changed generation between two anchored reads.

    A committed capsule always carries its label beside the commit marker that
    proved it.  So an anchored observation that parses the marker and then
    finds no label member did not observe a malformed capsule -- it observed a
    capsule being published or deleted underneath it.  Separating that from
    :class:`ProfileCustodyRecordError` keeps a caller from reporting a
    transient race as on-disk corruption, which is the difference between
    "retry the listing" and "this store is damaged".
    """


class ProfileCustodyPasswordError(ProfileCustodyError):
    """Raised when profile-password representation or proof is refused."""


class ProfileCustodyRecoverySecretError(ProfileCustodyError):
    """Raised when recovery-secret representation or proof is refused."""


class ProfileCustodyRefusedError(ProfileCustodyError):
    """Raised for a deliberate, stable current-custody refusal."""

    def __init__(
        self,
        refusal: ProfileCustodyRefusal,
        *,
        context: Mapping[str, object] | None = None,
        recovery_guidance: tuple[ProfileCustodyRecoveryGuidance, ...] = (),
        translated_message: str | None = None,
    ) -> None:
        """Initialize this public contract."""
        payload: dict[str, object] = {"refusal": refusal.value}
        if recovery_guidance:
            payload["recovery_guidance"] = tuple(item.value for item in recovery_guidance)
        if context is not None:
            payload.update(
                (key, value) for key, value in context.items() if key not in {"refusal", "recovery_guidance"}
            )
        super().__init__(refusal.value, context=payload, translated_message=translated_message)
        self.refusal = refusal
        self.recovery_guidance = recovery_guidance


class ProfileCustodyBusyRefusedError(ProfileCustodyRefusedError):
    """A refusal caused by load alone: repeating the identical call may succeed.

    Either the derivation child was started but had not attested before its
    budget ended, so no derivation began, or the installation's derivation
    permit or a started derivation did not finish before its deadline, so no
    result was used. Nothing about the host's limits or the password was
    learned. Its own class carries the retryable error code, because the base
    refusal also carries causes that no repetition can cure.
    """


class WipeTypeError(StorageError):
    """Raised when the wipe primitive receives a value it cannot overwrite.

    Zeroisation needs a mutable buffer; handing it an immutable ``bytes`` is a
    programming error whose damage is silent, because the caller believes key
    material was wiped when nothing was touched. The typed storage surface
    propagates it through domain boundaries; callers should catch
    :class:`WipeTypeError` rather than a builtin ``TypeError``.
    """


__all__ = [
    "ProfileArchiveCustodyFailure",
    "ProfileCustodyBusyRefusedError",
    "ProfileCustodyCapsuleUnfencedError",
    "ProfileCustodyConcurrentCapsuleChangeError",
    "ProfileCustodyError",
    "ProfileCustodyPasswordError",
    "ProfileCustodyPathAbsentError",
    "ProfileCustodyRecordError",
    "ProfileCustodyRecoveryGuidance",
    "ProfileCustodyRecoverySecretError",
    "ProfileCustodyRefusal",
    "ProfileCustodyRefusedError",
    "WipeTypeError",
]
