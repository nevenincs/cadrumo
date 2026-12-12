"""Publication records the profile grounding index, and runtime reads it only under the code that derived it.

Every case publishes a synthetic artifact through the real installer and reads
it back through the real runtime reader. Variant databases are byte copies of
a publication changed in place and republished under their own content
address, so admission's digest check holds and only the grounding records
differ.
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
from cadrumo.domain.calculations.registry import profile_grounding
from cadrumo.domain.calculations.registry.authority import IndexedRegistryAuthority, PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.authority_store import (
    AuthorityDescriptor,
    AuthorityStoreCorruptionError,
    SQLiteAuthorityReader,
)
from cadrumo.domain.calculations.registry.capture_scope_contract import derivation_digest
from cadrumo.domain.calculations.registry.profile_grounding import (
    build_profile_grounding_index,
    derive_profile_grounding,
    published_profile_grounding,
)
from cadrumo.domain.calculations.registry.profile_grounding_contract import PROFILE_GROUNDING_TABLES
from cadrumo.domain.calculations.registry.snapshot_proof import ValidatorSource

from ..pipeline.authority_publication import install_validated_authority_database
from .authority_generation_support import synthetic_authority_artifact

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_DESCRIPTOR_NAME = "authority.current.json"


@pytest.fixture(autouse=True)
def _own_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep admission receipts to this test's own storage, and start from a cold index cache."""
    monkeypatch.setattr(profile_grounding, "_grounding_index_cache", {})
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
        rows = connection.execute("SELECT module, sha256 FROM profile_grounding_sources ORDER BY module").fetchall()
    return tuple(ValidatorSource(str(module), str(sha256)) for module, sha256 in rows)


@contextmanager
def _operation(descriptor_path: Path) -> Generator[PinnedAuthorityOperation]:
    authority = IndexedRegistryAuthority(descriptor_path)
    try:
        with authority.operation() as operation:
            yield operation
    finally:
        authority.close()


def test_publication_records_the_grounding_the_registry_walk_inverts(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")

    with _operation(descriptor_path) as operation:
        published = published_profile_grounding(operation)
        walked = derive_profile_grounding(operation)
        index = build_profile_grounding_index(operation)

    assert published is not None
    assert published.members == walked.members
    assert published.contract == walked.contract
    assert {key: grounding.modelos for key, grounding in index.items()} == {
        key: tuple(members.modelos) for key, members in published.members.items()
    }


def test_a_grounding_derived_by_other_code_is_not_used_and_the_index_is_inverted_instead(tmp_path: Path) -> None:
    """A self-consistent contract naming a module source this process does not run leaves runtime walking."""
    descriptor_path = _publish(tmp_path / "published")
    sources = _recorded_sources(descriptor_path)
    edited = (ValidatorSource(sources[0].module, sha256_hex(b"other derivation source")), *sources[1:])
    key = "identity.synthetic-key-no-binding-consumes"
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "edited",
        (
            ("UPDATE profile_grounding_sources SET sha256 = ? WHERE module = ?", (edited[0].sha256, edited[0].module)),
            ("UPDATE profile_grounding_contract SET derivation_digest = ?", (derivation_digest(edited),)),
            # A row the old code recorded and the current code would not derive must not reach a reader.
            ("INSERT INTO profile_grounding_keys(profile_key) VALUES (?)", (key,)),
            (
                "INSERT INTO profile_grounding_members(profile_key, member_kind, member) VALUES (?, 'modelo', '303')",
                (key,),
            ),
        ),
    )

    with _operation(variant) as operation:
        reader = operation.reader
        assert isinstance(reader, SQLiteAuthorityReader)
        record = reader.profile_grounding_record()
        used = published_profile_grounding(operation)
        index = build_profile_grounding_index(operation)
        walked = derive_profile_grounding(operation)

    assert record is not None
    assert key in record.members
    assert used is None
    assert key not in index
    assert set(index) == set(walked.members)


def test_a_contract_whose_digest_does_not_name_its_sources_is_not_used(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "edited",
        (("UPDATE profile_grounding_contract SET derivation_digest = ?", (sha256_hex(b"no such closure"),)),),
    )

    reader = SQLiteAuthorityReader(variant)
    try:
        assert reader.profile_grounding() is None
    finally:
        reader.close()


def test_the_groundingless_earlier_format_is_admitted_and_its_index_inverted(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    with _operation(descriptor_path) as operation:
        expected = build_profile_grounding_index(operation)
    profile_grounding._grounding_index_cache.clear()
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "v7",
        (
            *((f"DROP TABLE {table}", ()) for table in reversed(PROFILE_GROUNDING_TABLES)),
            ("UPDATE authority_manifest SET format = ?", ("cadrumo-authority-sqlite-v7",)),
        ),
    )

    with _operation(variant) as operation:
        reader = operation.reader
        assert isinstance(reader, SQLiteAuthorityReader)
        assert reader.profile_grounding_record() is None
        assert reader.capture_scope() is not None
        assert build_profile_grounding_index(operation) == expected


def test_a_current_format_database_without_its_grounding_tables_is_refused(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "stripped",
        tuple((f"DROP TABLE {table}", ()) for table in reversed(PROFILE_GROUNDING_TABLES)),
    )

    with pytest.raises(AuthorityStoreCorruptionError, match="profile grounding"):
        SQLiteAuthorityReader(variant)


def test_grounding_rows_without_their_contract_are_refused(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path, tmp_path / "contractless", (("DELETE FROM profile_grounding_contract", ()),)
    )

    with pytest.raises(AuthorityStoreCorruptionError, match="profile grounding without its contract"):
        SQLiteAuthorityReader(variant)
