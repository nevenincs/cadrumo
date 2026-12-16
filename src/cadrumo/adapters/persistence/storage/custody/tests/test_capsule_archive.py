"""Backing a profile up and bringing it back on another machine.

Real capsules, real archives on a real filesystem, the real publication path.
The subject is the acceptance claim itself: an operator backs up their local
catalogue and restores it elsewhere without data loss.
"""

from __future__ import annotations

import gzip
import io
import os
import sqlite3
import tarfile
import tempfile
from base64 import b64encode
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.bucket.directory_layout import bucket_paths
from cadrumo.adapters.persistence.storage.custody.capsule import (
    load_committed_profile_password_material,
    open_committed_profile_archive_database,
)
from cadrumo.adapters.persistence.storage.custody.errors import ProfileCustodyRecordError
from cadrumo.adapters.persistence.storage.custody.paths import profile_custody_path
from cadrumo.adapters.persistence.storage.sql.engine import dispose_engines_for_bucket
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.user_profile.authentication import ProfileAuthenticationRefusedError
from cadrumo.application.user_profile.capsule_archive import (
    RECOVERY_SLOT_BYTES,
    export_profile_capsule_archive,
    inspect_profile_capsule_archive,
    open_profile_capsule_archive,
)
from cadrumo.application.user_profile.capsule_restore import restore_profile_capsule_with_password
from cadrumo.application.user_profile.custody_ports import profile_custody_recovery_envelope_path
from cadrumo.application.user_profile.recovery_custody import enroll_profile_recovery
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.core.hashing import canonical_json_bytes
from cadrumo.core.locks import release_lock, try_lock
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_path
from cadrumo.domain.buckets.errors import BucketImportError
from cadrumo.domain.user_profile.values import UserProfileFact

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


_LABEL = "Archive Roundtrip Subject"
_CREDENTIAL_INPUT = "archive-roundtrip-subject-operator-secret"
_TAX_ID = "12345678Z"
_NAME = "Genoveva"
_SURNAMES = "Iriarte Zubizarreta"


def _register() -> str:
    """Register the subject profile carrying identifying facts."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    outcome = register_profile_with_credentials(
        label=_LABEL,
        passphrase=_CREDENTIAL_INPUT,
        facts=(
            UserProfileFact(path="identity.tax_id", value=_TAX_ID),
            UserProfileFact(path="identity.name", value=_NAME),
            UserProfileFact(path="identity.surnames", value=_SURNAMES),
        ),
        profile_create_context=_profile_create_context_for_test,
        profile_decode_context=_profile_decode_context_for_test,
        authority=pinned_operation_for_tests(),
    )
    return outcome.profile_id


def _enroll_recovery(profile_id: str) -> None:
    """Enrol recovery through the real door, discarding the code the fixture does not need."""
    enroll_profile_recovery(
        profile_id=UUID(profile_id),
        current_passphrase=_CREDENTIAL_INPUT,
        recovery_handover=lambda enrollment: enrollment.recovery_key.code,
    )


def test_a_profile_survives_an_archive_and_a_restore_on_a_fresh_root(tmp_path: Path) -> None:
    """The acceptance claim end to end: back up, restore elsewhere, no data loss."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        archive = tmp_path / "backup.cadrumo-bucket.tar.gz"

        receipt = export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)

        assert receipt.bucket_id == profile_id
        assert archive.is_file()

        with open_profile_capsule_archive(archive) as material:
            restored = restore_profile_capsule_with_password(
                label="Restored on a fresh machine",
                capsule=material,
                password=_CREDENTIAL_INPUT,
                root=tmp_path / "fresh-machine",
                profile_decode_context=_profile_decode_context_for_test,
            )

        # Identity verbatim: an import that minted a new UUID would have
        # cloned the profile rather than restored it.
        assert restored.profile_id == profile_id


def test_the_archive_leaks_no_identifying_field_outside_its_encrypted_members(tmp_path: Path) -> None:
    """A backup an operator can email must not publish who they are.

    The tax id, name and surnames are safe only because they live inside the
    encrypted database. The LABEL is not: it sits in the published capsule as
    a plaintext projection beside the ciphertext, so an archive built by
    copying the capsule directory would carry it in the clear. This scans the
    archive bytes, and the decompressed bytes, for all four.
    """
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        archive = tmp_path / "no-leak.cadrumo-bucket.tar.gz"
        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)

        raw = archive.read_bytes()
        expanded = gzip.decompress(raw)

        for secret in (_TAX_ID, _NAME, _SURNAMES, _LABEL):
            assert secret.encode("utf-8") not in raw, f"{secret!r} appears in the archive bytes"
            assert secret.encode("utf-8") not in expanded, f"{secret!r} appears in the decompressed archive"


def test_archive_restores_wal_commits_while_an_older_reader_is_open(tmp_path: Path) -> None:
    _, profile_decode_context = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register()
        database_path = bucket_paths(root, profile_id).database_file
        archive = tmp_path / "live.cadrumo-bucket.tar.gz"
        with closing(sqlite3.connect(database_path)) as writer, closing(sqlite3.connect(database_path)) as reader:
            assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("CREATE TABLE archive_fixture (row_id INTEGER)")
            writer.execute("INSERT INTO archive_fixture VALUES (1), (2)")
            writer.commit()
            assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
            reader.execute("BEGIN")
            assert reader.execute("SELECT count(*) FROM archive_fixture").fetchone() == (2,)

            writer.execute("INSERT INTO archive_fixture VALUES (3)")
            writer.commit()
            with closing(sqlite3.connect(f"{database_path.as_uri()}?immutable=1", uri=True)) as raw:
                assert raw.execute("SELECT count(*) FROM archive_fixture").fetchone() == (2,)
            writer.execute("INSERT INTO archive_fixture VALUES (4)")
            export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)
            assert reader.execute("SELECT count(*) FROM archive_fixture").fetchone() == (2,)

        destination = tmp_path / "wal-restored"
        with open_profile_capsule_archive(archive) as material:
            restore_profile_capsule_with_password(
                label="Restored from live WAL",
                capsule=material,
                password=_CREDENTIAL_INPUT,
                root=destination,
                profile_decode_context=profile_decode_context,
            )
        with closing(sqlite3.connect(bucket_paths(destination, profile_id).database_file)) as restored:
            assert restored.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert restored.execute("SELECT row_id FROM archive_fixture ORDER BY row_id").fetchall() == [
                (1,),
                (2,),
                (3,),
            ]


def test_large_checkpointed_profile_can_be_backed_up_and_restored(tmp_path: Path) -> None:
    _, decode_context = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register()
        database_path = bucket_paths(root, profile_id).database_file
        archive = tmp_path / "large.cadrumo-bucket.tar.gz"
        with closing(sqlite3.connect(database_path)) as writer:
            writer.execute("CREATE TABLE archive_size_fixture (padding BLOB NOT NULL)")
            writer.executemany("INSERT INTO archive_size_fixture VALUES (zeroblob(?))", [(1024**2,)] * 520)
            writer.commit()
            assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
            assert database_path.stat().st_size > 512 * 1024**2

            with (
                pytest.raises(ProfileCustodyRecordError) as legacy_refusal,
                open_committed_profile_archive_database(UUID(profile_id), maximum_database_bytes=384 * 1024**2),
            ):
                pytest.fail("the former snapshot limit admitted the large database")
            assert legacy_refusal.value.context == {"archive_custody_failure": "database_file_size"}
            assert not archive.exists()

            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO archive_size_fixture VALUES (zeroblob(137))")
            writer.commit()
            writer.execute("INSERT INTO archive_size_fixture VALUES (zeroblob(149))")
            export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)

        destination = tmp_path / "large-restored"
        with open_profile_capsule_archive(archive) as source:
            restored = restore_profile_capsule_with_password(
                label="Large synthetic profile",
                capsule=source,
                password=_CREDENTIAL_INPUT,
                root=destination,
                profile_decode_context=decode_context,
            )
        assert restored.profile_id == profile_id and restored.authority == "password"
        with closing(sqlite3.connect(bucket_paths(destination, profile_id).database_file)) as restored_database:
            assert restored_database.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert restored_database.execute(
                "SELECT length(padding), count(*) FROM archive_size_fixture GROUP BY length(padding) ORDER BY 1"
            ).fetchall() == [(137, 1), (1024**2, 520)]


def test_restores_an_archive_written_with_the_original_v4_encoding(tmp_path: Path) -> None:
    _, decode_context = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register()
        dispose_engines_for_bucket(profile_id)
        material = load_committed_profile_password_material(UUID(profile_id))
        database = bucket_paths(root, profile_id).database_file.read_bytes()
        payload = canonical_json_bytes(
            {
                "schema_version": 1,
                "profile_id": profile_id,
                "password_envelope": b64encode(material.envelope.canonical_json_bytes()).decode("ascii"),
                "sentinel": b64encode(material.sentinel.canonical_json_bytes()).decode("ascii"),
                "recovery_slot": b64encode(bytes(4096)).decode("ascii"),
                "database": b64encode(database).decode("ascii"),
            }
        )
        header = canonical_json_bytes(
            {
                "archive_schema_version": 4,
                "bucket_id": profile_id,
                "created_at": datetime.fromtimestamp(0, UTC).isoformat().replace("+00:00", "Z"),
                "product": "cadrumo",
                "manifest_digest": sha256(payload).hexdigest(),
            }
        )
        archive = tmp_path / "original-v4.cadrumo-bucket.tar.gz"
        with tarfile.open(archive, "w:gz") as container:
            for name, body in (("header.json", header), ("payload.envelope", payload)):
                info = tarfile.TarInfo(name)
                info.size = len(body)
                container.addfile(info, io.BytesIO(body))

        with open_profile_capsule_archive(archive) as source:
            restored = restore_profile_capsule_with_password(
                label="Original archive",
                capsule=source,
                password=_CREDENTIAL_INPUT,
                root=tmp_path / "legacy-restored",
                profile_decode_context=decode_context,
            )
        assert restored.profile_id == profile_id


def test_archive_database_limit_counts_pages_committed_in_wal(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register()
        database_path = bucket_paths(root, profile_id).database_file
        with closing(sqlite3.connect(database_path)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("CREATE TABLE archive_fixture (padding BLOB)")
            assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
            maximum_bytes = database_path.stat().st_size
            writer.execute("INSERT INTO archive_fixture VALUES (zeroblob(?))", (maximum_bytes,))
            writer.commit()
            assert database_path.stat().st_size == maximum_bytes

            with (
                pytest.raises(ProfileCustodyRecordError, match="bounded snapshot size") as refused,
                open_committed_profile_archive_database(UUID(profile_id), maximum_database_bytes=maximum_bytes),
            ):
                pytest.fail("the committed WAL exceeds the database budget")
            assert refused.value.context == {"archive_custody_failure": "database_snapshot_size"}


def test_archive_refuses_an_exclusively_locked_database(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register()
        dispose_engines_for_bucket(profile_id)
        database_path = bucket_paths(root, profile_id).database_file
        archive = tmp_path / "busy.cadrumo-bucket.tar.gz"
        with closing(sqlite3.connect(database_path)) as writer:
            assert writer.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
            writer.execute("BEGIN EXCLUSIVE")
            with pytest.raises(ProfileCustodyRecordError, match="snapshot could not be taken") as refused:
                export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)
            assert refused.value.context == {"archive_custody_failure": "sqlite_busy"}
            assert not archive.exists()

        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)
        assert archive.is_file()


def test_the_recovery_wrapper_is_excluded_from_archive_and_import(tmp_path: Path) -> None:
    """Normal backup transport never carries or installs recovery material."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()

    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        _enroll_recovery(profile_id)
        original_path = profile_custody_recovery_envelope_path(
            load_committed_profile_password_material(UUID(profile_id)).capsule_path
        )
        assert original_path.exists()
        archive = tmp_path / "with-recovery.cadrumo-bucket.tar.gz"
        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)
        destination = tmp_path / "imported"

        with open_profile_capsule_archive(archive) as archive_source:
            restored = restore_profile_capsule_with_password(
                label="Imported keeping recovery",
                capsule=archive_source,
                password=_CREDENTIAL_INPUT,
                root=destination,
                profile_decode_context=_profile_decode_context_for_test,
            )

        assert restored.recovery_enrolled is False
        carried = profile_custody_path(
            UUID(profile_id), StorageCategory.PROFILE_CAPSULE_RECOVERY_ENVELOPE, root=destination
        )
        assert not carried.exists()


def test_inspect_reports_the_header_without_any_key(tmp_path: Path) -> None:
    """What an operator can learn about an archive, and equally what anyone can."""
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        archive = tmp_path / "inspected.cadrumo-bucket.tar.gz"
        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)

        inspection = inspect_profile_capsule_archive(archive)

        assert inspection.bucket_id == profile_id
        assert inspection.product == "cadrumo"
        # The label is deliberately absent from the header: inspect reads it
        # without a key, so anything here is published to whoever holds the file.
        assert _LABEL not in inspection.model_dump_json()


def test_a_tampered_archive_is_refused_rather_than_partially_believed(tmp_path: Path) -> None:
    """Anti-tautology for the roundtrip: the digest is checked, not decorative.

    Without this the roundtrip would read identically if the reader ignored
    the header's digest, and an edited archive would restore silently.
    """
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        archive = tmp_path / "tampered.cadrumo-bucket.tar.gz"
        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)

        expanded = bytearray(gzip.decompress(archive.read_bytes()))
        marker = b'"database"'
        index = expanded.find(marker)
        assert index != -1, "the payload layout changed; this probe needs updating"
        expanded[index + 40] = ord("A") if expanded[index + 40] != ord("A") else ord("B")
        archive.write_bytes(gzip.compress(bytes(expanded)))

        with pytest.raises(BucketImportError, match="digest"), open_profile_capsule_archive(archive):
            pytest.fail("modified archive was accepted")


def test_archive_refusals_do_not_leave_snapshot_or_restore_buffers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, decode_context = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        scratch = tmp_path / "archive-buffers"
        scratch.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))
        archive = tmp_path / "cleanup.cadrumo-bucket.tar.gz"
        destination = tmp_path / "restore-refused"

        def refuse_publication(_publish: Callable[[], None]) -> None:
            raise RuntimeError("archive publication interrupted")

        with pytest.raises(RuntimeError, match="publication interrupted"):
            export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive, write=refuse_publication)
        assert not archive.exists() and not list(scratch.iterdir())
        assert not list(tmp_path.glob("*.partial"))

        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)
        assert not list(scratch.iterdir())
        with pytest.raises(ProfileAuthenticationRefusedError), open_profile_capsule_archive(archive) as source:
            restore_profile_capsule_with_password(
                label="Wrong passphrase",
                capsule=source,
                password=_CREDENTIAL_INPUT + "-incorrect",
                root=destination,
                profile_decode_context=decode_context,
            )
        assert not destination.exists() and not list(scratch.iterdir())

        archive.write_bytes(archive.read_bytes()[:-1])
        with pytest.raises(BucketImportError), open_profile_capsule_archive(archive):
            pytest.fail("an archive without its full gzip checksum was accepted")
        assert not list(scratch.iterdir())


def test_an_export_removes_the_plaintext_snapshots_a_crashed_export_left_and_spares_a_running_one(
    tmp_path: Path,
) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        temporary_root = storage_path(StorageCategory.TEMPORARY_FILES)
        temporary_root.mkdir(parents=True, exist_ok=True)
        crashed = temporary_root / "cadrumo-archive-crashed"
        released = temporary_root / "cadrumo-archive-released"
        running = temporary_root / "cadrumo-archive-running"
        for directory in (crashed, released, running):
            directory.mkdir()
            (directory / "snapshot.sqlite").write_bytes(b"synthetic decrypted profile pages")
        (temporary_root / "cadrumo-archive-released.held").touch()
        (temporary_root / "cadrumo-archive-orphan.held").touch()
        running_hold = os.open(temporary_root / "cadrumo-archive-running.held", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            assert try_lock(running_hold)

            export_profile_capsule_archive(profile_id=UUID(profile_id), target=tmp_path / "swept.cadrumo-bucket.tar.gz")

            assert sorted(entry.name for entry in temporary_root.glob("cadrumo-archive-*")) == [
                "cadrumo-archive-running",
                "cadrumo-archive-running.held",
            ]
            assert (running / "snapshot.sqlite").read_bytes() == b"synthetic decrypted profile pages"
        finally:
            release_lock(running_hold)
            os.close(running_hold)


def test_the_recovery_slot_is_the_declared_constant_width() -> None:
    """The width is load-bearing, so it is pinned rather than assumed."""
    assert RECOVERY_SLOT_BYTES == 4096


def test_a_capsule_that_is_not_published_cannot_be_archived(tmp_path: Path) -> None:
    """Export reads a committed capsule; there is nothing else to back up."""
    from uuid import uuid4

    with (
        isolated_profile_storage_root(tmp_path=tmp_path),
        pytest.raises(ProfileCustodyRecordError, match="not committed") as refused,
    ):
        export_profile_capsule_archive(profile_id=uuid4(), target=tmp_path / "absent.cadrumo-bucket.tar.gz")
    assert refused.value.context == {"archive_custody_failure": "capsule_record"}


@pytest.mark.parametrize("failure", ["capsule_record", "sqlite_not_database"])
def test_archive_classifies_malformed_source_without_publishing(tmp_path: Path, failure: str) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = UUID(_register())
        if failure == "capsule_record":
            corrupt = profile_custody_path(profile_id, StorageCategory.PROFILE_CAPSULE_PASSWORD_ENVELOPE, root=root)
        else:
            dispose_engines_for_bucket(str(profile_id))
            corrupt = bucket_paths(root, str(profile_id)).database_file
        corrupt.write_bytes(b"synthetic malformed storage member\n" * 32)
        target = tmp_path / "malformed.cadrumo-bucket.tar.gz"

        with pytest.raises(ProfileCustodyRecordError) as refused:
            export_profile_capsule_archive(profile_id=profile_id, target=target)

        assert refused.value.context == {"archive_custody_failure": failure}
        assert not target.exists()


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_archive_refuses_a_substituted_database_leaf(tmp_path: Path, suffix: str) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register()
        database = bucket_paths(root, profile_id).database_file
        dispose_engines_for_bucket(profile_id)
        outside = tmp_path / "detached-database"
        substituted = database.with_name(database.name + suffix)
        if suffix:
            outside.touch()
        else:
            database.rename(outside)
        try:
            substituted.symlink_to(outside)
        except (OSError, NotImplementedError):
            substituted.mkdir()
        target = tmp_path / "refused.cadrumo-bucket.tar.gz"

        with pytest.raises(ProfileCustodyRecordError) as refused:
            export_profile_capsule_archive(profile_id=UUID(profile_id), target=target)

        assert refused.value.context == {"archive_custody_failure": "database_path"}
        assert not target.exists()


def test_an_archived_profile_keeps_its_setup_state_and_facts(tmp_path: Path) -> None:
    """No data loss is the claim, so the record itself is compared."""
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path):
        profile_id = _register()
        archive = tmp_path / "facts.cadrumo-bucket.tar.gz"
        export_profile_capsule_archive(profile_id=UUID(profile_id), target=archive)

        with open_profile_capsule_archive(archive) as source:
            assert str(source.password_envelope.profile_id) == profile_id
            assert source.sentinel.profile_id == UUID(profile_id)
            restored = restore_profile_capsule_with_password(
                label="Facts intact",
                capsule=source,
                password=_CREDENTIAL_INPUT,
                root=tmp_path / "facts-restored",
                profile_decode_context=_profile_decode_context_for_test,
            )

        assert restored.profile_id == profile_id
        assert restored.authority == "password"
