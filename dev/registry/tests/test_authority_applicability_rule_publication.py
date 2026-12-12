"""Publication records each modelo's declared applicability rule; runtime reads it under the code that chose it.

Every case publishes a synthetic artifact through the real installer and reads
it back through the real runtime reader. Variant databases are byte copies of
a publication changed in place and republished under their own content
address, so admission's digest check holds and only the rule records differ.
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
from cadrumo.domain.calculations.registry.applicability_rule_contract import APPLICABILITY_RULE_TABLES
from cadrumo.domain.calculations.registry.applicability_rule_publication import (
    declared_applicability_fragment,
    derive_applicability_rules,
    published_applicability_fragment,
)
from cadrumo.domain.calculations.registry.authority import IndexedRegistryAuthority, PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.authority_store import (
    AuthorityDescriptor,
    AuthorityStoreCorruptionError,
    SQLiteAuthorityReader,
)
from cadrumo.domain.calculations.registry.capture_scope_contract import derivation_digest
from cadrumo.domain.calculations.registry.profile_grounding_contract import PROFILE_GROUNDING_TABLES
from cadrumo.domain.calculations.registry.snapshot_proof import ValidatorSource

from ..pipeline.authority_publication import install_validated_authority_database
from .authority_generation_support import synthetic_authority_artifact

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_DESCRIPTOR_NAME = "authority.current.json"


@pytest.fixture(autouse=True)
def _own_storage(tmp_path: Path) -> Iterator[None]:
    """Keep admission receipts to this test's own storage."""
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
        rows = connection.execute("SELECT module, sha256 FROM applicability_rule_sources ORDER BY module").fetchall()
    return tuple(ValidatorSource(str(module), str(sha256)) for module, sha256 in rows)


@contextmanager
def _operation(descriptor_path: Path) -> Generator[PinnedAuthorityOperation]:
    authority = IndexedRegistryAuthority(descriptor_path)
    try:
        with authority.operation() as operation:
            yield operation
    finally:
        authority.close()


def test_publication_records_every_modelo_s_rule_as_its_revisions_declare_it(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")

    with _operation(descriptor_path) as operation:
        modelos = operation.modelo_ids()
        published = {modelo: published_applicability_fragment(operation, modelo) for modelo in modelos}
        declared = {modelo: declared_applicability_fragment(operation, modelo) for modelo in modelos}
        derived = derive_applicability_rules(operation)

    assert modelos
    assert set(derived.fragments) == set(modelos)
    for modelo in modelos:
        answered, fragment = published[modelo]
        assert answered
        selected = declared[modelo]
        assert fragment == (None if selected is None else selected[1])


def test_rules_chosen_by_other_code_are_not_used(tmp_path: Path) -> None:
    """A self-consistent contract naming a module source this process does not run leaves runtime reading revisions."""
    descriptor_path = _publish(tmp_path / "published")
    sources = _recorded_sources(descriptor_path)
    edited = (ValidatorSource(sources[0].module, sha256_hex(b"other selection source")), *sources[1:])
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "edited",
        (
            ("UPDATE applicability_rule_sources SET sha256 = ? WHERE module = ?", (edited[0].sha256, edited[0].module)),
            ("UPDATE applicability_rule_contract SET derivation_digest = ?", (derivation_digest(edited),)),
        ),
    )

    with _operation(variant) as operation:
        reader = operation.reader
        assert isinstance(reader, SQLiteAuthorityReader)
        assert reader.applicability_rules_record() is not None
        assert reader.applicability_rules() is None
        assert not any(published_applicability_fragment(operation, modelo)[0] for modelo in operation.modelo_ids())


def test_a_contract_whose_digest_does_not_name_its_sources_is_not_used(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "edited",
        (("UPDATE applicability_rule_contract SET derivation_digest = ?", (sha256_hex(b"no such closure"),)),),
    )

    reader = SQLiteAuthorityReader(variant)
    try:
        assert reader.applicability_rules() is None
    finally:
        reader.close()


def test_the_earlier_format_is_admitted_and_its_rules_read_from_revisions(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "v7",
        (
            *((f"DROP TABLE {table}", ()) for table in reversed(APPLICABILITY_RULE_TABLES)),
            *((f"DROP TABLE {table}", ()) for table in reversed(PROFILE_GROUNDING_TABLES)),
            ("UPDATE authority_manifest SET format = ?", ("cadrumo-authority-sqlite-v7",)),
        ),
    )

    with _operation(variant) as operation:
        reader = operation.reader
        assert isinstance(reader, SQLiteAuthorityReader)
        assert reader.applicability_rules_record() is None
        assert not any(published_applicability_fragment(operation, modelo)[0] for modelo in operation.modelo_ids())


def test_a_current_format_database_without_its_rule_tables_is_refused(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path,
        tmp_path / "stripped",
        tuple((f"DROP TABLE {table}", ()) for table in reversed(APPLICABILITY_RULE_TABLES)),
    )

    with pytest.raises(AuthorityStoreCorruptionError, match="applicability rule tables"):
        SQLiteAuthorityReader(variant)


def test_rule_rows_without_their_contract_are_refused(tmp_path: Path) -> None:
    descriptor_path = _publish(tmp_path / "published")
    variant = _republished_copy(
        descriptor_path, tmp_path / "contractless", (("DELETE FROM applicability_rule_contract", ()),)
    )

    with pytest.raises(AuthorityStoreCorruptionError, match="applicability rules without their contract"):
        SQLiteAuthorityReader(variant)
