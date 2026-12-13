from __future__ import annotations

import pytest

from ..authority import bundled_indexed_authority
from ..errors import RegistrySnapshotError

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def test_revisions_loads_each_directory_revision_in_directory_order() -> None:
    with bundled_indexed_authority().operation() as operation:
        for modelo_id in operation.modelo_ids():
            directory = operation.modelo_directory(modelo_id)

            loaded = operation.revisions(modelo_id)

            assert tuple(str(revision.id) for revision in loaded) == tuple(
                str(metadata.id) for metadata in directory.revisions
            )
            assert all(revision == operation.revision(modelo_id, str(revision.id)) for revision in loaded)


def test_revisions_refuses_an_unregistered_modelo() -> None:
    with bundled_indexed_authority().operation() as operation, pytest.raises(RegistrySnapshotError):
        operation.revisions("999")


def test_require_modelo_returns_the_normalized_id_of_a_registered_modelo() -> None:
    with bundled_indexed_authority().operation() as operation:
        registered = operation.modelo_ids()[0]

        assert operation.require_modelo(registered) == registered


def test_require_modelo_refuses_what_the_generation_does_not_register() -> None:
    with bundled_indexed_authority().operation() as operation:
        assert "999" not in operation.modelo_ids()
        with pytest.raises(RegistrySnapshotError, match="999"):
            operation.require_modelo("999")
