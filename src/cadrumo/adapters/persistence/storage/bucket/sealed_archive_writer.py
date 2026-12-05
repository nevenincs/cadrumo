"""Sealed bucket-export archive writer.

Writes a gzipped tar archive carrying the plaintext
:class:`ExportArchiveHeader` followed by the encrypted payload bytes.
The layout is fixed at exactly those two members: there is no optional
member, so the archive's shape is a constant rather than something the
header negotiates. Metadata for every tar member is normalised at
write time (timestamps pinned to the header's ``created_at``, mode
pinned to ``0o400``, ownership cleared) so two same-bucket exports
differ only in the header's ``created_at`` field.
"""

from __future__ import annotations

import gzip
import os
import tarfile
from collections.abc import Iterable
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .....core.external_constants import UTF_8_ENCODING
from .....core.fsync import fsync_parent_dir
from .....core.logging import get_logger
from .....core.product_identity import PRODUCT_IDENTITY
from .....core.profile_archive_limits import PROFILE_ARCHIVE_MAX_METADATA_BYTES, PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES
from ._sealed_archive_errors import SealedArchiveWriteError
from .export_archive_header import ExportArchiveHeader

_log = get_logger(__name__)

# Canonical member names. The layout MUST stay positional — the
# reader validates the order. New member kinds open a new archive
# schema version.
HEADER_MEMBER_NAME = "header.json"
PAYLOAD_MEMBER_NAME = "payload.envelope"
#: The archive's members, in the one order the reader accepts.
SEALED_ARCHIVE_MEMBER_NAMES = (HEADER_MEMBER_NAME, PAYLOAD_MEMBER_NAME)
CADRUMO_BUCKET_BUNDLE_SUFFIX = f".{PRODUCT_IDENTITY.python_package}-bucket.tar.gz"
FORMER_PRODUCT_BUCKET_BUNDLE_SUFFIX = ".aeat-bucket.tar.gz"

_NORMALISED_MODE = 0o400
_NORMALISED_UID = 0
_NORMALISED_GID = 0
_NORMALISED_UNAME = ""
_NORMALISED_GNAME = ""


def _normalised_tarinfo(name: str, size: int, instant: datetime) -> tarfile.TarInfo:
    """Construct a :class:`tarfile.TarInfo` with host-leak-free metadata.

    Every module that writes a member into a sealed-archive tar MUST
    use this helper rather than constructing :class:`tarfile.TarInfo`
    directly. Codified by the sealed-archive-metadata-normalisation
    rule candidate. Pins the modification time to the supplied
    instant, the mode to ``0o400`` (operator-read only), and clears
    ownership so the archive byte-stream is reproducible across
    hosts.
    """
    info = tarfile.TarInfo(name)
    info.size = size
    info.mtime = int(instant.timestamp())
    info.mode = _NORMALISED_MODE
    info.uid = _NORMALISED_UID
    info.gid = _NORMALISED_GID
    info.uname = _NORMALISED_UNAME
    info.gname = _NORMALISED_GNAME
    info.type = tarfile.REGTYPE
    return info


def write_sealed_archive(
    target_path: Path,
    *,
    header: ExportArchiveHeader,
    payload: Iterable[bytes],
    payload_size: int,
) -> None:
    """Write the sealed archive at ``target_path``.

    Args:
        target_path: Operator-specified output path. Must be writable
            and must not exist (the writer refuses to overwrite a
            sealed archive to avoid accidental clobber; remove the
            file first if a re-export is intended).
        header: Strict-validated :class:`ExportArchiveHeader`. The
            writer serialises it to UTF-8 JSON as the first archive
            member.
        payload: Opaque chunks written verbatim as the second member.
        payload_size: Exact expected byte count for the payload member.

    Raises:
        SealedArchiveWriteError: When ``target_path`` carries the wrong
            suffix, already exists, the payload disagrees with its size or
            digest, or the underlying IO write fails.
    """
    _require_unoccupied_target(target_path)
    if not payload_size:
        raise SealedArchiveWriteError("sealed-archive write refused: empty payload has nothing to decrypt")
    if not 0 < payload_size <= PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES:
        raise SealedArchiveWriteError(
            "sealed-archive write refused: payload is outside the member size limit",
        )
    header_bytes = header.model_dump_json().encode(UTF_8_ENCODING)
    if len(header_bytes) > PROFILE_ARCHIVE_MAX_METADATA_BYTES:
        raise SealedArchiveWriteError("sealed-archive write refused: header exceeds the member size limit")
    instant = header.created_at
    # Staged at a unique sibling and moved into place only once every member
    # is written. Building directly at the operator's path meant a failure
    # part-way through left a partial tarball exactly where a complete archive
    # was expected: the next reader saw an apparently valid file with a
    # truncated layout, and a retry could not use the no-overwrite guard above
    # without the operator deleting the wreckage by hand.
    staging_path = target_path.with_name(f"{target_path.name}.{uuid4().hex}.partial")
    staging_owned = False
    try:
        with staging_path.open("xb") as staged:
            staging_owned = True
            with gzip.GzipFile(filename="", fileobj=staged, mode="wb", mtime=0, compresslevel=1) as archive:
                header_info = _normalised_tarinfo(HEADER_MEMBER_NAME, len(header_bytes), instant)
                _write_member(archive, header_info, (header_bytes,))
                payload_info = _normalised_tarinfo(PAYLOAD_MEMBER_NAME, payload_size, instant)
                digest = _write_member(archive, payload_info, payload)
                if digest != header.manifest_digest:
                    raise SealedArchiveWriteError("sealed-archive write refused: payload digest changed during writing")
                archive.write(bytes(2 * tarfile.BLOCKSIZE))
                archive.write(bytes(-archive.tell() % tarfile.RECORDSIZE))
            staged.flush()
            os.fsync(staged.fileno())
        if os.name == "nt":
            # Windows rename fails if the destination exists, including on removable media.
            os.rename(staging_path, target_path)
        else:
            # POSIX rename can replace a destination that appeared during compression.
            os.link(staging_path, target_path)
            _discard_staging_archive(staging_path)
        staging_owned = False
        # The rename is only a directory-entry change until that entry is
        # durable. Without this the archive can survive a crash as a name
        # pointing at nothing, which the no-overwrite guard above then
        # refuses to let the operator re-export over.
        fsync_parent_dir(target_path)
    except OSError as exc:
        raise SealedArchiveWriteError(
            f"sealed-archive write to {target_path!s} failed: {type(exc).__name__}: {exc}",
        ) from exc
    finally:
        if staging_owned:
            _discard_staging_archive(staging_path)


def _require_unoccupied_target(path: Path) -> None:
    if path.name.endswith(FORMER_PRODUCT_BUCKET_BUNDLE_SUFFIX):
        raise SealedArchiveWriteError(
            "sealed-archive write refused: former-product bundle suffix is incompatible with Cadrumo",
        )
    if not path.name.endswith(CADRUMO_BUCKET_BUNDLE_SUFFIX):
        raise SealedArchiveWriteError(
            f"sealed-archive write refused: target must end with {CADRUMO_BUCKET_BUNDLE_SUFFIX!r}",
        )
    if path.exists():
        raise SealedArchiveWriteError(
            f"sealed-archive write refused: target_path {path!s} already exists; "
            "remove it first if a re-export is intended",
        )


def _write_member(archive: gzip.GzipFile, member: tarfile.TarInfo, chunks: Iterable[bytes]) -> str:
    """Write one fixed tar member with an exact stream length and return its digest."""
    archive.write(member.tobuf(format=tarfile.USTAR_FORMAT))
    remaining = member.size
    digest = sha256()
    for chunk in chunks:
        remaining -= len(chunk)
        if remaining < 0:
            raise SealedArchiveWriteError("sealed-archive write refused: member exceeded its declared size")
        archive.write(chunk)
        digest.update(chunk)
    if remaining:
        raise SealedArchiveWriteError("sealed-archive write refused: member ended before its declared size")
    archive.write(bytes(-member.size % tarfile.BLOCKSIZE))
    return digest.hexdigest()


def _discard_staging_archive(staging_path: Path) -> None:
    """Remove the staged archive, ignoring an already-absent file.

    Failure to clean up must not mask the write failure being unwound, so a
    removal error is swallowed here; the residue carries the ``.partial``
    suffix that marks it as never having been a complete archive.
    """
    try:
        staging_path.unlink(missing_ok=True)
    except OSError:
        _log.warning("sealed-archive staging cleanup failed", exc_info=True)


__all__ = [
    "CADRUMO_BUCKET_BUNDLE_SUFFIX",
    "FORMER_PRODUCT_BUCKET_BUNDLE_SUFFIX",
    "HEADER_MEMBER_NAME",
    "PAYLOAD_MEMBER_NAME",
    "SEALED_ARCHIVE_MEMBER_NAMES",
    "write_sealed_archive",
]
