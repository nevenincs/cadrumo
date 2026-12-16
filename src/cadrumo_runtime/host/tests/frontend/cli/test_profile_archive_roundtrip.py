"""Real-CLI roundtrip for the sealed profile-archive backup surface.

The acceptance anchor for "the operator backs up their local catalogue to an
archive and restores it on a fresh machine without data loss": a real
invocation writes a sealed, AEAD-encrypted archive, ``inspect`` reads its
header without any key, and ``config profile archive import`` republishes it into a
storage root that has never seen the profile, with the ledger intact.

Three contract facts this module encodes, each a deliberate decision rather
than an accident of the implementation:

**Restore takes the archive, and there is no ``archive import`` verb.** An
archive and a capsule directory differ only in how their material is READ;
both produce a ``ProfileCapsuleSource`` and reach one shared publication
authority. A second import verb would be a second door onto that authority,
and would leave an operator guessing which of two commands restores a backup.

**The archive carries no label.** A published capsule stores the operator's
chosen label in plaintext beside the ciphertext, so packing the directory
verbatim would leak it to anyone holding the file. The label is supplied by
the operator at restore instead, which is why the restores below name one.

**Restore does not switch the active profile.** Republishing a profile is not
a claim that the operator wants to work in it. An earlier version of this
surface switched automatically and asserted a notice for it; that behaviour is
gone deliberately, not lost.

No mocks. Real registration, real Argon2id, real AEAD sealing, real archive
bytes on disk, the real Click command tree.
"""

from __future__ import annotations

import json
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import Result

from cadrumo.adapters.persistence.profile.tests.profile_registration import register_cli_profile
from cadrumo.adapters.persistence.storage.bucket.directory_layout import bucket_paths
from cadrumo.adapters.persistence.storage.bucket.export_archive_header import ARCHIVE_SCHEMA_VERSION
from cadrumo.adapters.persistence.storage.custody.filesystem import PROFILE_CUSTODY_DATA_FILE_MAX_BYTES
from cadrumo.adapters.persistence.storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_profile_storage,
    isolated_profile_storage_root,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.tests.cli_envelope import unwrap_schema_envelope
from cadrumo.tests.os_keychain_hook import require_os_credential_store
from cadrumo.tests.privacy_helpers import assert_public_profile_id_not_leaked
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import native_cli_profile_server

from ...native_profile_facts import native_general_iva_facts
from .cli_runner import invoke_cached_cli, invoke_unbound_cli

__all__ = ["isolated_profile_storage"]

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
]
_BOOKED_YEAR = filing_year_envelope().horizon


def _invoke(args: list[str]) -> Result:
    return invoke_cached_cli(args)


def _test_passphrase() -> str:
    from cadrumo.core.config import load_settings

    return load_settings().cadrumo_dev_test_database_password.get_secret_value()


def _create_profile(name: str, *, tax_id: str) -> str:
    """Register the profile through the shared CLI registration door."""
    return register_cli_profile(
        label=name,
        facts={
            **native_general_iva_facts(),
            "identity.tax_id": tax_id,
            "activities.description": "design",
            "identity.name": "Archive",
            "identity.surnames": "Roundtrip",
        },
        log_in=False,
    )


def _archive_export(name: str, out: Path, *, json_format: bool = True) -> Result:
    args = ["config", "profile", "archive", "export", name, "--output", str(out)]
    if json_format:
        args = ["--format", "json", *args]
    return _invoke_authenticated_profile(name, args)


def _archive_inspect(source: Path, *, json_format: bool = True) -> Result:
    args = ["config", "profile", "archive", "inspect", "--file", str(source)]
    if json_format:
        args = ["--format", "json", *args]
    return _invoke(args)


def _restore_from(source: Path, *, label: str, json_format: bool = True) -> Result:
    """Restore an archive through the one restore door, which takes either shape."""
    args = ["config", "profile", "archive", "import", label, "--file", str(source), "--secrets-stdin"]
    if json_format:
        args = ["--format", "json", *args]
    return invoke_cached_cli(args, input=f'{{"passphrase": "{_test_passphrase()}"}}')


def _write_bank_csv(csv_path: Path, *rows: int) -> None:
    csv_path.write_text(
        "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID\n"
        + "".join(
            f"{_BOOKED_YEAR}-02-1{row},Client SL,Factura {row},60{row}.00,EUR,txn-archive-{row}\n" for row in rows
        ),
        encoding="utf-8",
    )


def _seed_transaction(csv_path: Path, *, profile_name: str) -> None:
    _write_bank_csv(csv_path, 1)
    r = _invoke_authenticated_profile(
        profile_name,
        ["app", "ledger", "import", "--file", str(csv_path), "--provider", "csv"],
    )
    assert r.exit_code == 0, r.output


def _invoke_authenticated_profile(profile_name: str, args: list[str]) -> Result:
    """Invoke one profile worker command with the fixture's one-use password."""
    from cadrumo.core.config import load_settings

    with native_cli_profile_server(load_settings().cadrumo_storage_root):
        result = invoke_cached_cli(
            ("--profile", profile_name, "--profile-secrets-stdin", *args),
            input=json.dumps({"profile_passphrase": _test_passphrase()}),
        )
    assert _test_passphrase() not in result.output
    return result


# ---------------------------------------------------------------------------
# Export/restore roundtrip (cross-host transport)
# ---------------------------------------------------------------------------


def test_archive_export_restore_roundtrip(tmp_path: Path) -> None:
    """A sealed archive restores full profile state in a fresh root.

    This is the transport a real disk-failure recovery uses, and it is the
    acceptance capability itself. The archive is portable because it carries
    the profile's own custody, so the profile password is what opens it on the
    new host; no recovery material is involved on either side.

    The ledger row is the payload that proves "without data loss" -- an
    archive that restored an empty but structurally valid profile would pass
    every other assertion here.
    """
    from cadrumo.core.bucket_pointer import resolve_active_bucket_id
    from cadrumo.core.config import load_settings

    csv_path = tmp_path / "bank.csv"
    _create_profile("profile", tax_id="12345678Z")
    _seed_transaction(csv_path, profile_name="profile")

    source_bucket_id = resolve_active_bucket_id()
    assert source_bucket_id is not None
    database_path = bucket_paths(load_settings().cadrumo_storage_root, source_bucket_id).database_file
    with closing(sqlite3.connect(database_path)) as database, database:
        database.execute("CREATE TABLE archive_size_fixture (padding BLOB NOT NULL)")
        database.execute(
            "INSERT INTO archive_size_fixture VALUES (zeroblob(?))", (PROFILE_CUSTODY_DATA_FILE_MAX_BYTES,)
        )
    assert database_path.stat().st_size > PROFILE_CUSTODY_DATA_FILE_MAX_BYTES

    archive_path = tmp_path / "profile-backup.cadrumo-bucket.tar.gz"
    r_export = _archive_export("profile", archive_path)
    assert r_export.exit_code == 0, r_export.output
    assert_public_profile_id_not_leaked(r_export.output, source_bucket_id)
    assert archive_path.is_file()

    from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
    from cadrumo.core.config import override_settings
    from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

    # Decoding a stored transaction resolves registry facts, so a direct read
    # holds the same authority lease a CLI invocation holds.
    with (
        override_settings(cadrumo_active_profile=source_bucket_id),
        bundled_indexed_authority().operation() as operation,
    ):
        original_transactions = tuple(
            every_transaction(TransactionCatalogueRepository(bucket_id=source_bucket_id), operation=operation).values()
        )
    assert len(original_transactions) == 1

    # Restore into a fresh, disjoint storage root: proves the archive is a
    # true portable backup, not merely a same-host convenience copy.
    restore_root = tmp_path / "restore-root"
    with isolated_profile_storage_root(tmp_path=restore_root) as storage_root:
        r_restore = _restore_from(archive_path, label="Restored From Archive")
        assert r_restore.exit_code == 0, r_restore.output

        # Identity is preserved verbatim: bucket identity IS profile identity,
        # so a restore that minted a new id would have cloned the records
        # rather than recovered them, and every reference the operator holds
        # would dangle.
        assert (storage_root / "buckets" / source_bucket_id).is_dir()
        restored_database = bucket_paths(storage_root, source_bucket_id).database_file
        with closing(sqlite3.connect(restored_database)) as database:
            padding = database.execute("SELECT length(padding) FROM archive_size_fixture").fetchall()
        assert padding == [(PROFILE_CUSTODY_DATA_FILE_MAX_BYTES,)]

        with (
            override_settings(cadrumo_active_profile=source_bucket_id),
            bundled_indexed_authority().operation() as operation,
        ):
            restored_transactions = tuple(
                every_transaction(
                    TransactionCatalogueRepository(bucket_id=source_bucket_id), operation=operation
                ).values()
            )

    assert restored_transactions == original_transactions


def _ledger_row_count(database: sqlite3.Connection) -> int:
    (count,) = database.execute(
        "SELECT count(*) FROM secure_objects WHERE namespace = ?", (TRANSACTION_CATALOGUE_NAMESPACE.namespace,)
    ).fetchone()
    # The namespace holds one encrypted object per transaction and nothing else: membership is the row index.
    return int(count)


@pytest.mark.os_keychain
def test_archive_export_restores_wal_rows_from_a_resumed_native_worker(tmp_path: Path) -> None:
    """Export through resume while the original worker and a pre-commit reader are still live.

    Every command after ``config login`` names only the profile, so each one resumes the
    session the login custodied in the OS credential store.
    """
    require_os_credential_store()
    from cadrumo.core.config import load_settings

    name = "archive-wal-resume"
    profile_id = _create_profile(name, tax_id="12345678Z")
    root = load_settings().cadrumo_storage_root
    archive_path = tmp_path / "resumed.cadrumo-bucket.tar.gz"
    csv_path = tmp_path / "bank.csv"
    database_path = bucket_paths(root, profile_id).database_file
    import_args = ["--profile", name, "app", "ledger", "import", "--file", str(csv_path), "--provider", "csv"]

    with native_cli_profile_server(root):
        login = invoke_unbound_cli(
            ["--format", "json", "config", "login", name, "--secrets-stdin"],
            input=json.dumps({"passphrase": _test_passphrase()}),
        )
        assert login.exit_code == 0, login.output
        assert unwrap_schema_envelope(login.output)["session_persisted"] is True

        _write_bank_csv(csv_path, 1, 2)
        seeded = invoke_unbound_cli(import_args)
        assert seeded.exit_code == 0, seeded.output
        with closing(sqlite3.connect(database_path)) as reader:
            assert reader.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
            reader.execute("BEGIN")
            assert _ledger_row_count(reader) == 2, seeded.output

            _write_bank_csv(csv_path, 3)
            imported = invoke_unbound_cli(import_args)
            assert imported.exit_code == 0, imported.output
            with closing(sqlite3.connect(f"{database_path.as_uri()}?immutable=1", uri=True)) as raw:
                assert _ledger_row_count(raw) == 2
            with closing(sqlite3.connect(database_path)) as current:
                assert _ledger_row_count(current) == 3

            exported = invoke_unbound_cli(
                ["--profile", name, "config", "profile", "archive", "export", name, "--output", str(archive_path)],
            )
            assert exported.exit_code == 0, exported.output
            assert _ledger_row_count(reader) == 2

    with isolated_profile_storage_root(tmp_path=tmp_path / "restored") as restore_root:
        restored = _restore_from(archive_path, label="Restored from live WAL")
        assert restored.exit_code == 0, restored.output
        with closing(sqlite3.connect(bucket_paths(restore_root, profile_id).database_file)) as database:
            assert database.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert _ledger_row_count(database) == 3


def test_archive_file_does_not_expose_identity_cleartext(tmp_path: Path) -> None:
    """A transfer archive exposes no profile identity outside the AEAD envelope.

    A gestor needs a bundle suitable for cross-host or email transfer. Only
    header metadata may be in clear; the NIF, name, surnames and the
    operator's chosen LABEL must all stay inside the encrypted member.

    The label is the one an obvious implementation gets wrong: it lives in
    plaintext inside a published capsule, so an archive built by packing the
    capsule directory verbatim would carry it in the clear.
    """
    _create_profile("profile-identity", tax_id="12345678Z")

    archive_path = tmp_path / "profile-identity-transfer.cadrumo-bucket.tar.gz"
    r_export = _archive_export("profile-identity", archive_path)
    assert r_export.exit_code == 0, r_export.output
    assert archive_path.is_file()

    member_payloads: dict[str, bytes] = {}
    with tarfile.open(archive_path, mode="r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            extracted = archive.extractfile(member)
            assert extracted is not None
            member_payloads[member.name] = extracted.read()

    assert set(member_payloads) == {"header.json", "payload.envelope"}
    joined_members = b"\n".join(member_payloads.values())
    for forbidden in (b"12345678Z", b"Archive", b"Roundtrip", b"profile-identity"):
        assert forbidden not in joined_members

    assert b"identity.tax_id" not in member_payloads["header.json"]


# ---------------------------------------------------------------------------
# Inspect: read-only header preview
# ---------------------------------------------------------------------------


def test_archive_inspect_reads_header_without_decrypting(tmp_path: Path) -> None:
    """``inspect`` reports the header with no profile ever unlocked.

    It is a pure plaintext-header read and must stay reachable when an
    operator wants to check a backup file before deciding whether to restore
    it -- which is precisely the moment they may have no working profile.
    """
    _create_profile("profile3", tax_id="00001500M")

    archive_path = tmp_path / "profile3-backup.cadrumo-bucket.tar.gz"
    r_export = _archive_export("profile3", archive_path)
    assert r_export.exit_code == 0, r_export.output

    inspect_root = tmp_path / "inspect-root"
    with isolated_profile_storage_root(tmp_path=inspect_root):
        r_inspect = _archive_inspect(archive_path)
        assert r_inspect.exit_code == 0, r_inspect.output
        payload = unwrap_schema_envelope(r_inspect.output)
        assert payload["archive_schema_version"] == ARCHIVE_SCHEMA_VERSION
        assert isinstance(payload["created_at"], str)
        assert payload["created_at"]
        # Everything inspect prints is readable by anyone holding the file, so
        # the operator's chosen label must not be among it.
        assert "profile3" not in r_inspect.output


def test_archive_inspect_refuses_missing_file(tmp_path: Path) -> None:
    """``inspect`` refuses cleanly (no traceback) when the archive is absent."""
    missing = tmp_path / "does-not-exist.cadrumo-bucket.tar.gz"
    r = _archive_inspect(missing)
    assert r.exit_code != 0, r.output
    assert "Traceback" not in r.output


# ---------------------------------------------------------------------------
# Anti-tautology: a corrupted archive must refuse restore, not silently succeed
# ---------------------------------------------------------------------------


def test_archive_restore_refuses_corrupted_payload(tmp_path: Path) -> None:
    """Tampering with the sealed payload bytes refuses the restore.

    Flips one byte inside the AEAD-encrypted payload member. AEAD
    authentication must catch this at decryption; a passing restore here would
    mean the seal provides no tamper protection at all, and every other
    assertion in this module would be worthless.
    """
    _create_profile("profile4", tax_id="00001501Y")

    archive_path = tmp_path / "profile4-backup.cadrumo-bucket.tar.gz"
    r_export = _archive_export("profile4", archive_path)
    assert r_export.exit_code == 0, r_export.output

    extract_dir = tmp_path / "extracted"
    extract_dir.mkdir()
    with tarfile.open(archive_path, mode="r:gz") as archive:
        archive.extractall(extract_dir, filter="data")

    payload_path = extract_dir / "payload.envelope"
    assert payload_path.is_file()
    raw = bytearray(payload_path.read_bytes())
    assert len(raw) > 16
    raw[-8] ^= 0xFF  # Flip a byte deep inside the AEAD ciphertext/tag region.
    payload_path.write_bytes(bytes(raw))

    tampered_path = tmp_path / "profile4-backup-tampered.cadrumo-bucket.tar.gz"
    with tarfile.open(tampered_path, mode="w:gz") as archive:
        for member_name in ("header.json", "payload.envelope"):
            member_path = extract_dir / member_name
            assert member_path.is_file()
            archive.add(member_path, arcname=member_name)

    restore_root = tmp_path / "restore-tampered-root"
    with isolated_profile_storage_root(tmp_path=restore_root):
        r_restore = _restore_from(tampered_path, label="Tampered")
        assert r_restore.exit_code != 0, r_restore.output
        assert "Traceback" not in r_restore.output


def test_archive_restore_refuses_an_identity_already_published(tmp_path: Path) -> None:
    """Restoring over a live profile of the same identity is refused.

    Bucket identity is profile identity, so republishing an archive into the
    root that already holds that identity would collide with a capsule the
    operator is actively using. The refusal must not leak the raw id.
    """
    from cadrumo.core.bucket_pointer import resolve_active_bucket_id

    _create_profile("profile5", tax_id="00001502F")
    source_bucket_id = resolve_active_bucket_id()
    assert source_bucket_id is not None

    archive_path = tmp_path / "profile5-backup.cadrumo-bucket.tar.gz"
    r_export = _archive_export("profile5", archive_path)
    assert r_export.exit_code == 0, r_export.output

    # Restore into the SAME storage root, where the identity already exists.
    r_restore = _restore_from(archive_path, label="Collision")
    assert r_restore.exit_code != 0, r_restore.output
    assert_public_profile_id_not_leaked(r_restore.output, source_bucket_id)
    assert "Traceback" not in r_restore.output
