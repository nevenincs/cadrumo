"""Verify sealed archive size checks precede any oversized member reads."""

from __future__ import annotations

import gzip
import tarfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from ......core.profile_archive_limits import PROFILE_ARCHIVE_MAX_METADATA_BYTES, PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES
from .._sealed_archive_errors import SealedArchiveLayoutError, SealedArchiveWriteError
from ..export_archive_header import ARCHIVE_SCHEMA_VERSION, ExportArchiveHeader
from ..sealed_archive_reader import open_sealed_archive
from ..sealed_archive_writer import HEADER_MEMBER_NAME, PAYLOAD_MEMBER_NAME, write_sealed_archive

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


def _header() -> ExportArchiveHeader:
    return ExportArchiveHeader(
        product="cadrumo",
        bucket_id="4334c746-ed37-4154-ba6a-c80b7fbbf5b0",
        manifest_digest="a" * 64,
        archive_schema_version=ARCHIVE_SCHEMA_VERSION,
        created_at=datetime.fromtimestamp(0, UTC),
    )


def test_reader_refuses_oversized_header_before_reading_any_body(tmp_path: Path) -> None:
    path = tmp_path / "header.cadrumo-bucket.tar.gz"
    info = tarfile.TarInfo(HEADER_MEMBER_NAME)
    info.size = PROFILE_ARCHIVE_MAX_METADATA_BYTES + 1
    path.write_bytes(gzip.compress(info.tobuf()))

    with pytest.raises(SealedArchiveLayoutError, match=r"header\.json.*size ceiling"), open_sealed_archive(path):
        pytest.fail("the oversized header was accepted")


def test_reader_refuses_oversized_payload_before_reading_any_body(tmp_path: Path) -> None:
    path = tmp_path / "payload.cadrumo-bucket.tar.gz"
    header = _header().model_dump_json().encode()
    header_info = tarfile.TarInfo(HEADER_MEMBER_NAME)
    header_info.size = len(header)
    payload_info = tarfile.TarInfo(PAYLOAD_MEMBER_NAME)
    payload_info.size = PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES + 1
    path.write_bytes(
        gzip.compress(header_info.tobuf() + header.ljust(tarfile.BLOCKSIZE, b"\x00") + payload_info.tobuf())
    )

    with pytest.raises(SealedArchiveLayoutError, match=r"payload\.envelope.*size ceiling"), open_sealed_archive(path):
        pytest.fail("the oversized payload was accepted")


def test_writer_refuses_oversized_payload_before_publication(tmp_path: Path) -> None:
    path = tmp_path / "payload.cadrumo-bucket.tar.gz"

    with pytest.raises(SealedArchiveWriteError, match="size limit"):
        write_sealed_archive(path, header=_header(), payload=(), payload_size=PROFILE_ARCHIVE_MAX_PAYLOAD_BYTES + 1)

    assert not list(tmp_path.iterdir())
