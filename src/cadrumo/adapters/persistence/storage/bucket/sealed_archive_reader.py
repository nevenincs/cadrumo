"""Stream the two regular members of a sealed bucket-export archive."""

from __future__ import annotations

import json
import os
import stat
import sys
import tarfile
import zlib
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .....core.product_identity import PRODUCT_IDENTITY
from .....core.profile_archive_limits import PROFILE_ARCHIVE_MAX_METADATA_BYTES, PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES
from .....core.type_guards import is_str_keyed_dict
from ._sealed_archive_errors import SealedArchiveHeaderError, SealedArchiveLayoutError, SealedArchivePayloadError
from .export_archive_header import ExportArchiveHeader
from .sealed_archive_writer import (
    CADRUMO_BUCKET_BUNDLE_SUFFIX,
    FORMER_PRODUCT_BUCKET_BUNDLE_SUFFIX,
    HEADER_MEMBER_NAME,
    PAYLOAD_MEMBER_NAME,
)

if sys.platform == "win32":
    from .....core.windows_file_handle import open_unfollowed_windows_descriptor

if TYPE_CHECKING:
    from typing import BinaryIO

_CHUNK_BYTES = 1024 * 1024
# This allows gzip's worst-case compression overhead and tar framing.
_MAX_ARCHIVE_BYTES = PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES * 101 // 100 + 2 * PROFILE_ARCHIVE_MAX_METADATA_BYTES


@contextmanager
def open_sealed_archive(source: Path) -> Generator[tuple[ExportArchiveHeader, Iterator[bytes]]]:
    """Open bounded opaque payload chunks under the validated archive header.

    Complete iteration validates the tar end marker, gzip checksum and
    manifest digest. Any material consumed before that is still provisional.
    """
    _validate_source_suffix(source)
    try:
        with os.fdopen(_open_descriptor(source), "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= _MAX_ARCHIVE_BYTES:
                raise SealedArchiveLayoutError("sealed-archive source is not a bounded regular file")
            archive = _ArchiveGzipStream(stream, metadata.st_size)
            header_info = _read_member_info(archive, HEADER_MEMBER_NAME, PROFILE_ARCHIVE_MAX_METADATA_BYTES)
            header = _parse_header(archive.read(header_info.size))
            _read_padding(archive, header_info.size)
            payload_info = _read_member_info(archive, PAYLOAD_MEMBER_NAME, PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES)
            chunks = _read_payload(archive, payload_info.size, header.manifest_digest)
            yield header, chunks
            for _ in chunks:
                pass
    except (tarfile.HeaderError, UnicodeDecodeError) as exc:
        raise SealedArchiveLayoutError("sealed-archive tar header is invalid") from exc
    except (OSError, EOFError, zlib.error) as exc:
        raise SealedArchivePayloadError("sealed archive could not be read completely") from exc


class _ArchiveGzipStream:
    """Bound decompression to one gzip stream, including its checksum and end."""

    def __init__(self, stream: BinaryIO, size: int) -> None:
        self._stream = stream
        self._remaining = size
        self._decoder = zlib.decompressobj(wbits=31)
        self.position = 0

    def read(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size and not self._decoder.eof:
            compressed = self._decoder.unconsumed_tail
            if not compressed:
                compressed = self._stream.read(min(_CHUNK_BYTES, self._remaining))
                if not compressed:
                    raise EOFError("sealed archive gzip stream ended before its checksum")
                self._remaining -= len(compressed)
            data.extend(self._decoder.decompress(compressed, size - len(data)))
            if self._decoder.eof and (self._decoder.unused_data or self._remaining or self._stream.read(1)):
                raise SealedArchiveLayoutError("sealed archive contains trailing gzip data")
        self.position += len(data)
        return bytes(data)


def _open_descriptor(path: Path) -> int:
    if sys.platform == "win32":
        return open_unfollowed_windows_descriptor(
            path,
            0x80000000,
            link_like_message="sealed-archive source is a reparse point",
            directory_message="sealed-archive source is a directory",
        )
    return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)


def _validate_source_suffix(path: Path) -> None:
    if path.name.endswith(FORMER_PRODUCT_BUCKET_BUNDLE_SUFFIX):
        raise SealedArchiveHeaderError(
            "sealed-archive read refused: former-product bundle suffix is incompatible with Cadrumo; "
            "the archive was not opened, migrated, copied, renamed, unpacked, or deleted",
        )
    if not path.name.endswith(CADRUMO_BUCKET_BUNDLE_SUFFIX):
        raise SealedArchiveLayoutError(f"sealed-archive source must end with {CADRUMO_BUCKET_BUNDLE_SUFFIX!r}")


def _read_member_info(archive: _ArchiveGzipStream, name: str, maximum_bytes: int) -> tarfile.TarInfo:
    # Parse one fixed block. TarFile.next processes extensions before returning
    # their effective member, which would let an extension allocate first.
    member = tarfile.TarInfo.frombuf(archive.read(tarfile.BLOCKSIZE), "utf-8", "strict")
    if member.name != name or member.type != tarfile.REGTYPE or member.linkname:
        raise SealedArchiveLayoutError(
            f"sealed-archive members must be exactly {HEADER_MEMBER_NAME!r} and {PAYLOAD_MEMBER_NAME!r}; "
            f"expected {name!r}"
        )
    if not 0 < member.size <= maximum_bytes:
        raise SealedArchiveLayoutError(f"sealed-archive member {name!r} is outside its size ceiling")
    return member


def _parse_header(data: bytes) -> ExportArchiveHeader:
    try:
        raw: object = json.loads(data)
    except (ValueError, RecursionError):
        raw = None
    if not is_str_keyed_dict(raw) or raw.get("product") != PRODUCT_IDENTITY.python_package:
        raise SealedArchiveHeaderError(
            "sealed-archive header does not identify the canonical Cadrumo bundle format; "
            "payload members were not read",
        )
    try:
        return ExportArchiveHeader.model_validate_json(data)
    except ValueError as exc:
        raise SealedArchiveHeaderError(f"sealed-archive header schema validation failed: {exc}") from exc


def _read_padding(archive: _ArchiveGzipStream, size: int) -> None:
    padding = -size % tarfile.BLOCKSIZE
    if archive.read(padding) != bytes(padding):
        raise SealedArchiveLayoutError("sealed-archive member padding is invalid")


def _read_payload(archive: _ArchiveGzipStream, size: int, expected_digest: str) -> Iterator[bytes]:
    digest = sha256()
    remaining = size
    while remaining:
        chunk = archive.read(min(remaining, _CHUNK_BYTES))
        if not chunk:
            raise SealedArchivePayloadError("sealed-archive payload ended before its declared size")
        remaining -= len(chunk)
        digest.update(chunk)
        yield chunk
    _read_padding(archive, size)
    marker = 2 * tarfile.BLOCKSIZE
    expected_trailer = marker + (-(archive.position + marker) % tarfile.RECORDSIZE)
    if archive.read(expected_trailer + 1) != bytes(expected_trailer):
        raise SealedArchiveLayoutError("sealed-archive members must be exactly the two required regular files")
    if digest.hexdigest() != expected_digest:
        raise SealedArchivePayloadError("archive payload does not match the digest its header declares")


__all__ = ["open_sealed_archive"]
