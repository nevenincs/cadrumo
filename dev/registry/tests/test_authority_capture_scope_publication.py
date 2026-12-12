"""Publication records the registry's capture answers, and runtime reads them only under the code that derived them.

Every case publishes a synthetic artifact through the real installer, which
builds, proves, derives and installs the database exactly as a full
publication does, and reads it back through the real runtime reader. Variant
databases are byte copies of a publication changed in place and republished
under their own content address, so admission's digest check holds and only
the capture-scope records differ.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from cadrumo.core.config import override_settings
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.storage_materialization import ensure_storage_tree
from cadrumo.domain.calculations.registry.authority import IndexedRegistryAuthority, PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.authority_store import (
    AUTHORITY_DATABASE_FORMAT,
    AuthorityDescriptor,
    AuthorityStoreCorruptionError,
    SQLiteAuthorityReader,
)
from cadrumo.domain.calculations.registry.capture_scope import derive_capture_scope, published_capture_scope
from cadrumo.domain.calculations.registry.capture_scope_contract import CAPTURE_SCOPE_TABLES, derivation_digest
from cadrumo.domain.calculations.registry.snapshot_proof import ValidatorSource

from ..pipeline.authority_publication import install_validated_authority_database
from .authority_generation_support import synthetic_authority_artifact

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_DESCRIPTOR_NAME = "authority.current.json"


@pytest.fixture(autouse=True)
def _own_storage(tmp_path: Path) -> Iterator[None]:
    """Keep admission receipts to a provisioned storage root of this test's own."""
    with override_settings(cadrumo_storage_root=tmp_path / "storage"):
        ensure_storage_tree()
        yield


def _publish(destination: Path) -> Path:
    install_validated_authority_database(
        synthetic_authority_artifact(), destination=destination, require_current=lambda: None
    )
    return destination / _DESCRIPTOR_NAME


def _database(descriptor_path: Path) -> Path:
    return descriptor_path.parent / AuthorityDescriptor.read(descriptor_path).database


def _republished_copy(
    descriptor_path: Path, directory: Path, statements: tuple[tuple[str, tuple[object, ...]], ...]
) -> Path:
    """Copy a publication, change its database in place and publish the copy under its own digest."""
    source = AuthorityDescriptor.read(descriptor_path)
    directory.mkdir()
    staging = directory / "staged.sqlite3"
    shutil.copyfile(_database(descriptor_path), staging)
    with closing(sqlite3.connect(staging)) as connection:
        for statement, parameters in statements:
            connection.execute(statement, parameters)
        connection.commit()
    payload = staging.read_bytes()
    digest = sha256_hex(payload)
    staging.replace(directory / f"authority-{digest}.sqlite3")
    (directory / _DESCRIPTOR_NAME).write_bytes(
        AuthorityDescriptor(
            database=f"authority-{digest}.sqlite3",
            database_size=len(payload),
            database_sha256=digest,
            logical_generation=source.logical_generation,
        ).to_bytes()
    )
    return directory / _DESCRIPTOR_NAME


def _recorded_sources(descriptor_path: Path) -> tuple[ValidatorSource, ...]:
    uri = _database(descriptor_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        rows = connection.execute("SELECT module, sha256 FROM capture_scope_sources ORDER BY module").fetchall()
    return tuple(ValidatorSource(str(module), str(sha256)) for module, sha256 in rows)


@contextmanager
def _operation(descriptor_path: Path) -> Generator[PinnedAuthorityOperation]:
    with IndexedRegistryAuthority(descriptor_path).operation() as operation:
        yield operation


def test_publication_records_the_capture_scope_runtime_derives_for_every_supported_year(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")

    with _operation(descriptor_path) as operation:
        published = published_capture_scope(operation)
        derived = derive_capture_scope(operation).scope
        years = operation.supported_filing_years().years

    assert published is not None
    assert published == derived
    assert set(published.filed_register_modelos) == set(years)
    uri = _database(descriptor_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        (recorded_format,) = connection.execute("SELECT format FROM authority_manifest").fetchone()
    assert recorded_format == AUTHORITY_DATABASE_FORMAT


def test_a_scope_derived_by_other_code_is_not_used(tmp_path: Path) -> None:
    """A self-consistent contract naming a module source this process does not run leaves runtime deriving."""
    descriptor_path = _publish(tmp_path / "published")
    sources = _recorded_sources(descriptor_path)
    edited = (ValidatorSource(sources[0].module, sha256_hex(b"other derivation source")), *sources[1:])
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "edited",
        (
            ("UPDATE capture_scope_sources SET sha256 = ? WHERE module = ?", (edited[0].sha256, edited[0].module)),
            ("UPDATE capture_scope_contract SET derivation_digest = ?", (derivation_digest(edited),)),
        ),
    )

    reader = SQLiteAuthorityReader(variant)
    try:
        record = reader.capture_scope_record()
        used = reader.capture_scope()
    finally:
        reader.close()

    assert record is not None
    assert record.contract.digest == derivation_digest(edited)
    assert used is None


def test_a_contract_whose_digest_does_not_name_its_sources_is_not_used(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "edited",
        (("UPDATE capture_scope_contract SET derivation_digest = ?", (sha256_hex(b"no such closure"),)),),
    )

    reader = SQLiteAuthorityReader(variant)
    try:
        assert reader.capture_scope() is None
    finally:
        reader.close()


def test_a_scopeless_earlier_format_is_admitted_without_a_scope(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "v6",
        (
            *((f"DROP TABLE {table}", ()) for table in reversed(CAPTURE_SCOPE_TABLES)),
            ("UPDATE authority_manifest SET format = ?", ("cadrumo-authority-sqlite-v6",)),
        ),
    )

    reader = SQLiteAuthorityReader(variant)
    try:
        assert reader.capture_scope_record() is None
        assert reader.capture_scope() is None
        assert reader.snapshot_proof_contract() is not None
    finally:
        reader.close()


def test_a_current_format_database_without_its_capture_scope_is_refused(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "stripped",
        tuple((f"DROP TABLE {table}", ()) for table in reversed(CAPTURE_SCOPE_TABLES)),
    )

    with pytest.raises(AuthorityStoreCorruptionError, match="capture scope"):
        SQLiteAuthorityReader(variant)
