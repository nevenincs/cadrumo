"""Export an encrypted profile snapshot and read the same custody for restore.

The archive carries the password envelope, DEK sentinel and encrypted
database under the existing profile password. Recovery and the plaintext
profile label never travel in the archive.
"""

from __future__ import annotations

import json
import os
from base64 import b64decode, b64encode
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel

from ...core.config import load_settings
from ...core.errors.hierarchy import CadrumoError
from ...core.hashing import bounded_canonical_json_bytes, canonical_json_bytes
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.product_identity import PRODUCT_IDENTITY
from ...core.profile_archive_limits import PROFILE_ARCHIVE_MAX_DATABASE_BYTES, PROFILE_ARCHIVE_MAX_METADATA_BYTES
from ...core.storage_environment import ensure_storage_root
from ...core.storage_taxonomy import StorageCategory
from ...core.storage_taxonomy_locations import storage_path
from ...core.time.clock import now as clock_now
from ...core.type_guards import is_str_keyed_dict
from .capsule_restore import ProfileCapsuleSource, read_profile_capsule_source
from .custody_ports import (
    ProfileArchiveDatabase,
    ProfileCapsuleArchiveHeaderMaterial,
    open_profile_capsule_archive_container,
    open_profile_custody_archive_source,
    parse_profile_custody_capsule_members,
    profile_capsule_archive_schema_version,
    write_profile_capsule_archive_container,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from pathlib import Path
    from typing import BinaryIO
    from uuid import UUID

    from .custody_ports import ProfileCustodyCapsuleSourceMaterial

RECOVERY_SLOT_BYTES: Final = 4096
PROFILE_CAPSULE_ARCHIVE_SUFFIX: Final = f".{PRODUCT_IDENTITY.python_package}-bucket.tar.gz"
_PAYLOAD_SCHEMA_VERSION: Final = 1
# The original writer emits sorted, compact JSON, with the database first.
_DATABASE_PREFIX: Final = b'{"database":"'
_METADATA_KEYS: Final = {"password_envelope", "profile_id", "recovery_slot", "schema_version", "sentinel"}
_DIGEST_MEMBER_LENGTH_BYTES: Final = 8


class ProfileCapsuleArchiveError(CadrumoError):
    """Raised when an archive cannot be written or cannot be read back."""


@dataclass(frozen=True, slots=True)
class RestorableProfileCapsule:
    """Open capsule material and the digest of the exact members to publish."""

    source: ProfileCapsuleSource
    digest: ContentDigest


def refuse_unwritable_profile_capsule_archive_target(target: Path) -> None:
    """Refuse an invalid or occupied destination before reading the profile."""
    if not target.name.endswith(PROFILE_CAPSULE_ARCHIVE_SUFFIX):
        raise ProfileCapsuleArchiveError(
            translated_message="cli.config.profile.archive.refusal.export_suffix",
            context={"suffix": PROFILE_CAPSULE_ARCHIVE_SUFFIX},
        )
    if target.exists():
        raise ProfileCapsuleArchiveError(
            translated_message="cli.config.profile.archive.refusal.export_target_exists",
        )


class ProfileCapsuleArchiveReceipt(BaseModel):
    """Non-secret record of one archive export."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    target: str
    archive_schema_version: int
    recovery_enrolled: bool
    """Whether the source profile was enrolled when the archive was made."""


class ProfileCapsuleArchiveInspection(BaseModel):
    """The plaintext header fields disclosed without a key."""

    model_config = STRICT_FROZEN_CONFIG

    product: str
    bucket_id: BucketId
    archive_schema_version: int
    created_at: datetime
    manifest_digest: str


def export_profile_capsule_archive(
    *,
    profile_id: UUID,
    target: Path,
    root: Path | None = None,
    now: datetime | None = None,
    write: Callable[[Callable[[], None]], None] | None = None,
) -> ProfileCapsuleArchiveReceipt:
    """Stream a committed SQLite snapshot to an atomically published archive."""
    with open_profile_custody_archive_source(
        profile_id, maximum_database_bytes=PROFILE_ARCHIVE_MAX_DATABASE_BYTES, root=root
    ) as (source, recovery_enrolled):
        if source.password_envelope.profile_id != profile_id:
            raise ProfileCapsuleArchiveError("published capsule names a different profile than the export target")
        tail = _encode_metadata(source)
        digest = sha256()
        payload_size = 0
        for chunk in _encode_payload(source.database, tail):
            digest.update(chunk)
            payload_size += len(chunk)
        archive_schema_version = profile_capsule_archive_schema_version()
        header = ProfileCapsuleArchiveHeaderMaterial(
            product=PRODUCT_IDENTITY.python_package,
            bucket_id=str(profile_id),
            manifest_digest=digest.hexdigest(),
            archive_schema_version=archive_schema_version,
            created_at=(now or clock_now()).astimezone(UTC),
        )

        def publish() -> None:
            write_profile_capsule_archive_container(
                target, header=header, payload=_encode_payload(source.database, tail), payload_size=payload_size
            )

        if write is None:
            publish()
        else:
            write(publish)
    return ProfileCapsuleArchiveReceipt(
        bucket_id=str(profile_id),
        target=str(target),
        archive_schema_version=archive_schema_version,
        recovery_enrolled=recovery_enrolled,
    )


def inspect_profile_capsule_archive(source: Path) -> ProfileCapsuleArchiveInspection:
    """Report the plaintext header after validating the bounded container."""
    with open_profile_capsule_archive_container(source) as contents:
        header = contents.header
    return ProfileCapsuleArchiveInspection(
        product=header.product,
        bucket_id=header.bucket_id,
        archive_schema_version=header.archive_schema_version,
        created_at=header.created_at,
        manifest_digest=header.manifest_digest,
    )


@contextmanager
def open_profile_capsule_archive(source: Path) -> Generator[ProfileCapsuleSource]:
    """Decode bounded ciphertext to a private file held through restore."""
    # The decoded database is plaintext profile data, so it stays under the storage root, never in process temp.
    # It is unnamed (unlinked on POSIX, delete-on-close on Windows), so a crash leaves nothing to sweep.
    temporary_root = ensure_storage_root(storage_path(StorageCategory.TEMPORARY_FILES, settings=load_settings()))
    with (
        TemporaryFile(dir=temporary_root) as temporary,
        os.fdopen(temporary.fileno(), "r+b", closefd=False) as database,
    ):
        with open_profile_capsule_archive_container(source) as contents:
            size, metadata = _decode_payload(contents.payload, database)
            header = contents.header
        yield _parse_members(metadata, database=ProfileArchiveDatabase(database, size), bucket_id=header.bucket_id)


@contextmanager
def open_restorable_profile_capsule(source: Path) -> Generator[RestorableProfileCapsule]:
    """Read material once and hold the exact digested database through publication."""
    if source.is_dir():
        material = read_profile_capsule_source(source)
        yield RestorableProfileCapsule(source=material, digest=_capsule_source_digest(material))
    else:
        with open_profile_capsule_archive(source) as material:
            yield RestorableProfileCapsule(source=material, digest=_capsule_source_digest(material))


def _capsule_source_digest(source: ProfileCapsuleSource) -> ContentDigest:
    """Digest the three members a restore publishes, each framed by its length."""
    digest = sha256()
    for member in (source.password_envelope.canonical_json_bytes(), source.sentinel.canonical_json_bytes()):
        digest.update(len(member).to_bytes(_DIGEST_MEMBER_LENGTH_BYTES, "big"))
        digest.update(member)
    database = source.database
    size = len(database) if isinstance(database, bytes) else database.size_bytes
    digest.update(size.to_bytes(_DIGEST_MEMBER_LENGTH_BYTES, "big"))
    for chunk in (database,) if isinstance(database, bytes) else database.chunks():
        digest.update(chunk)
    return digest.hexdigest()


def _encode_metadata(source: ProfileCustodyCapsuleSourceMaterial[ProfileArchiveDatabase]) -> bytes:
    return bounded_canonical_json_bytes(
        {
            "schema_version": _PAYLOAD_SCHEMA_VERSION,
            "profile_id": str(source.password_envelope.profile_id),
            "password_envelope": b64encode(source.password_envelope.canonical_json_bytes()).decode("ascii"),
            "sentinel": b64encode(source.sentinel.canonical_json_bytes()).decode("ascii"),
            "recovery_slot": b64encode(bytes(RECOVERY_SLOT_BYTES)).decode("ascii"),
        },
        maximum_bytes=PROFILE_ARCHIVE_MAX_METADATA_BYTES,
        subject="profile capsule archive metadata",
    )


def _encode_payload(database: ProfileArchiveDatabase, metadata: bytes) -> Iterator[bytes]:
    yield _DATABASE_PREFIX
    for chunk in database.chunks():
        yield b64encode(chunk)
    yield b'",' + metadata[1:]


def _decode_payload(chunks: Iterator[bytes], database: BinaryIO) -> tuple[int, bytes]:
    first = next(chunks, b"")
    if not first.startswith(_DATABASE_PREFIX):
        raise ProfileCapsuleArchiveError("archive payload is missing the canonical database member")
    data = first[len(_DATABASE_PREFIX) :]
    size = 0
    while True:
        encoded, quote, tail = data.partition(b'"')
        # Retain the final quantum to validate padding only at the closing quote.
        boundary = len(encoded) if quote else max(0, (len(encoded) - 4) // 4 * 4)
        decoded = _decode_database_block(encoded[:boundary], final=bool(quote))
        size += len(decoded)
        if size > PROFILE_ARCHIVE_MAX_DATABASE_BYTES:
            raise ProfileCapsuleArchiveError("archive database exceeds its byte limit")
        database.write(decoded)
        if quote:
            if not size:
                raise ProfileCapsuleArchiveError("archive database is empty")
            return size, _read_metadata(tail, chunks)
        following = next(chunks, b"")
        if not following:
            raise ProfileCapsuleArchiveError("archive database member is unterminated")
        data = encoded[boundary:] + following


def _decode_database_block(encoded: bytes, *, final: bool) -> bytes:
    try:
        if not final and b"=" in encoded:
            raise ValueError("premature base64 padding")
        return b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ProfileCapsuleArchiveError("archive payload carries a malformed database member") from exc


def _read_metadata(first: bytes, chunks: Iterator[bytes]) -> bytes:
    if len(first) > PROFILE_ARCHIVE_MAX_METADATA_BYTES:
        raise ProfileCapsuleArchiveError("archive capsule metadata exceeds its byte limit")
    tail = bytearray(first)
    for chunk in chunks:
        if len(tail) + len(chunk) > PROFILE_ARCHIVE_MAX_METADATA_BYTES:
            raise ProfileCapsuleArchiveError("archive capsule metadata exceeds its byte limit")
        tail.extend(chunk)
    if not tail.startswith(b","):
        raise ProfileCapsuleArchiveError("archive payload is missing capsule metadata")
    return b"{" + tail[1:]


def _parse_members(metadata: bytes, *, database: ProfileArchiveDatabase, bucket_id: str) -> ProfileCapsuleSource:
    try:
        payload: object = json.loads(metadata)
        canonical = canonical_json_bytes(payload)
    except (ValueError, RecursionError) as exc:
        raise ProfileCapsuleArchiveError("archive capsule metadata is not readable canonical JSON") from exc
    if not is_str_keyed_dict(payload) or payload.keys() != _METADATA_KEYS or canonical != metadata:
        raise ProfileCapsuleArchiveError("archive capsule metadata is not the canonical member set")
    if payload["schema_version"] != _PAYLOAD_SCHEMA_VERSION or payload["profile_id"] != bucket_id:
        raise ProfileCapsuleArchiveError("archive payload layout or profile identity disagrees with its header")
    if _member(payload, "recovery_slot") != bytes(RECOVERY_SLOT_BYTES):
        raise ProfileCapsuleArchiveError("archive recovery slot must be empty and of constant width")
    source = parse_profile_custody_capsule_members(
        envelope_bytes=_member(payload, "password_envelope"),
        sentinel_bytes=_member(payload, "sentinel"),
        database=database,
    )
    if (
        str(source.password_envelope.profile_id) != bucket_id
        or source.sentinel.profile_id != source.password_envelope.profile_id
    ):
        raise ProfileCapsuleArchiveError("archive members do not agree on one profile identity")
    return ProfileCapsuleSource(source.password_envelope, source.sentinel, source.database)


def _member(payload: dict[str, object], key: str) -> bytes:
    raw = payload[key]
    if not isinstance(raw, str):
        raise ProfileCapsuleArchiveError(f"archive payload is missing its {key}")
    try:
        return b64decode(raw, validate=True)
    except ValueError as exc:
        raise ProfileCapsuleArchiveError(f"archive payload carries a malformed {key}") from exc


__all__ = [
    "PROFILE_CAPSULE_ARCHIVE_SUFFIX",
    "RECOVERY_SLOT_BYTES",
    "ProfileCapsuleArchiveError",
    "ProfileCapsuleArchiveInspection",
    "ProfileCapsuleArchiveReceipt",
    "RestorableProfileCapsule",
    "export_profile_capsule_archive",
    "inspect_profile_capsule_archive",
    "open_profile_capsule_archive",
    "open_restorable_profile_capsule",
    "refuse_unwritable_profile_capsule_archive_target",
]
