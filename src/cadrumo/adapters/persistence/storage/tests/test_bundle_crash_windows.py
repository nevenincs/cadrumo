"""Crash-injection tests for atomic sealed archive transport."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import pytest

from .....domain.buckets.errors import BucketExportError, BucketImportError
from ..bucket.export_archive_header import ARCHIVE_SCHEMA_VERSION, ExportArchiveHeader
from ..bucket.sealed_archive_reader import open_sealed_archive
from ..bucket.sealed_archive_writer import write_sealed_archive

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "abababab-abab-4bab-8bab-abababababab"
_INSTANT = datetime(2026, 7, 2, 12, 0, 0, tzinfo=UTC)
_PAYLOAD = b"sealed-archive encrypted payload bytes for the crash-window test" * 32


def _write_valid_archive(path: Path, *, payload: bytes = _PAYLOAD, bucket_id: str = _BUCKET_ID) -> None:
    write_sealed_archive(
        path,
        header=ExportArchiveHeader(
            product="cadrumo",
            bucket_id=bucket_id,
            manifest_digest=sha256(payload).hexdigest(),
            archive_schema_version=ARCHIVE_SCHEMA_VERSION,
            created_at=_INSTANT,
        ),
        payload=(payload,),
        payload_size=len(payload),
    )


def _truncate(path: Path, *, keep_fraction: float) -> None:
    raw = path.read_bytes()
    path.write_bytes(raw[: max(1, int(len(raw) * keep_fraction))])


def _corrupt_midstream(path: Path) -> None:
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    path.write_bytes(bytes(raw))


class TestBundleExportCrashWindow:
    def test_untruncated_archive_reads_cleanly(self, tmp_path: Path) -> None:
        # Anti-tautology: an intact archive round-trips through the reader, so
        # the damage tests' refusals are caused by the damage, not by the
        # archive being unreadable in general.
        archive = tmp_path / "profile.cadrumo-bucket.tar.gz"
        _write_valid_archive(archive)

        with open_sealed_archive(archive) as (header, chunks):
            assert header.bucket_id == _BUCKET_ID
            assert b"".join(chunks) == _PAYLOAD

    def test_truncated_archive_is_rejected_at_read(self, tmp_path: Path) -> None:
        # A torn write that damages the gzip stream is caught at
        # read time as the documented typed payload error, never a raw builtin.
        for keep in (0.3, 0.5, 0.8, 0.99):
            archive = tmp_path / f"trunc-{keep}.cadrumo-bucket.tar.gz"
            _write_valid_archive(archive)
            _truncate(archive, keep_fraction=keep)
            with pytest.raises(BucketImportError), open_sealed_archive(archive):
                pass

    def test_corrupted_archive_is_rejected_at_read(self, tmp_path: Path) -> None:
        # A member/layout corruption is detected at read time (gzip-CRC / tar
        # layer) and surfaces as a BucketImportError before any decryption.
        archive = tmp_path / "profile.cadrumo-bucket.tar.gz"
        _write_valid_archive(archive)
        _corrupt_midstream(archive)

        with pytest.raises(BucketImportError), open_sealed_archive(archive):
            pass

    def test_writer_refuses_to_overwrite_an_existing_target(self, tmp_path: Path) -> None:
        # Refuse-overwrite is why a torn export never clobbers a prior good
        # archive: a re-export to the same path is refused rather than
        # silently replacing the (possibly good) file.
        archive = tmp_path / "profile.cadrumo-bucket.tar.gz"
        _write_valid_archive(archive)

        with pytest.raises(BucketExportError):
            _write_valid_archive(archive)
