"""A catalogue read fetches the rendering rows of the revisions it reads, and no other.

A store holds one revision for each quarter of two quarterly modelos, each over
its own rendering body. Loading it reads no rendering row; reading one revision
reads its own row once, in its own storage access after the load has returned,
and yields the revision that was saved. A row stored under a revision's
rendering digest that was written again since the catalogue was read, so that
its stored revision is no longer the one the catalogue was read with, refuses
that revision, naming it, while every other revision reads. Once the session
the catalogue was read in has ended, a revision read before stays the value
that was read, and one not read yet refuses as storage refuses without a
session.
"""

from __future__ import annotations

from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue

from .....core.authority_grade import RegistryAuthorityGrade
from .....core.casilla_id import validated_casilla_id
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from .....domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from .....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ...storage.errors import StorageSessionUnavailableError
from ...storage.secure_object_namespaces import MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET_ID = "6e1d9c8b-7f60-4b4c-8d3e-2f1a0b9c8d7e"
_RENDERINGS = MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE
_BODIES = 8
_QUARTERS = ("1T", "2T", "3T", "4T")
_CASILLAS = {
    "130": validated_casilla_id("01"),
    "303": validated_casilla_id("iva.base-imponible", surface="_BASE"),
}


def _captured(operation: PinnedAuthorityOperation, modelo: str, period: Period) -> CalculationRevision:
    snapshot = operation.snapshot(
        modelo, filing_year=period.filing_year, period=period.code, grade=RegistryAuthorityGrade.CALCULATION
    )
    layout = operation.form_layout(snapshot.modelo.id, snapshot.revision.id)
    if layout is not None:
        snapshot = snapshot.model_copy(
            update={"revision": snapshot.revision.model_copy(update={"form_layouts": (layout,)})}
        )
    rendering = CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)
    work_unit_id = derive_work_unit_id(
        bucket_id=_BUCKET_ID,
        modelo=modelo,
        filing_year=period.filing_year,
        period=period,
        revision_id=snapshot.snapshot_ref.revision_id,
    )
    values = {_CASILLAS[modelo]: "100.00"}
    at = datetime(period.filing_year, 1, 2, 9, 0, 0, tzinfo=UTC)
    return CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=work_unit_id,
            input_values_by_casilla_id=values,
            binding_overrides={},
            casilla_values={},
            source_transaction_ids=(),
            filing_instance_evidence=None,
            source_provenance=(),
            rendering_snapshot=rendering,
        ),
        work_unit_id=work_unit_id,
        registry_snapshot_ref=snapshot.snapshot_ref,
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id=values,
        filing_instance_evidence=None,
        rendering_snapshot=rendering,
        created_at=at,
        updated_at=at,
        source_provenance=(),
    )


def _unit(revision: CalculationRevision) -> WorkUnit:
    ref = revision.registry_snapshot_ref
    period = Period.from_year_and_code(ref.modelo_year, ref.period)
    return WorkUnit(
        work_unit_id=revision.work_unit_id,
        bucket_id=_BUCKET_ID,
        modelo=ref.modelo,
        filing_year=ref.modelo_year,
        period=period,
        revision_id=ref.revision_id,
        name=f"{ref.modelo}-{period.code}",
        created_at=revision.created_at,
        updated_at=revision.created_at,
    )


@contextmanager
def _seeded_store(
    tmp_path: Path,
) -> Generator[tuple[TestRuntimeProfile, PinnedAuthorityOperation, tuple[CalculationRevision, ...]]]:
    """Store one revision per unit, each over its own rendering body, and yield the revisions stored."""
    operation = published_authority_operation()
    horizon = filing_year_envelope().horizon
    per_year = len(_CASILLAS) * len(_QUARTERS)
    years = range(horizon - _BODIES // per_year + 1, horizon + 1)
    revisions = tuple(
        _captured(operation, modelo, Period.from_year_and_code(year, code))
        for modelo in _CASILLAS
        for year in years
        for code in _QUARTERS
    )
    assert (
        len({revision.rendering_snapshot.rendering_digest for revision in revisions if revision.rendering_snapshot})
        == _BODIES
    )
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        WorkUnitCatalogueRepository(objects=profile.repository).save(
            build_work_unit_catalogue(tuple(_unit(revision) for revision in revisions))
        )
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(
            CalculationRevisionCatalogue(
                revisions={revision.calculation_revision_id: revision for revision in revisions}
            ),
            operation=operation,
        )
        yield profile, operation, revisions


@pytest.fixture
def rendering_rows_read(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, ...]]]:
    """Record the rendering keys of each storage access that reads rendering rows, reading them as before."""
    accesses: list[tuple[str, ...]] = []
    load_many = SecureObjectRepository.load_many_current

    def loading(self: SecureObjectRepository, namespace: str, object_keys: Iterable[str], **arguments: Any) -> Any:
        keys = tuple(object_keys)
        if namespace == _RENDERINGS.namespace:
            accesses.append(keys)
        return load_many(self, namespace, keys, **arguments)

    monkeypatch.setattr(SecureObjectRepository, "load_many_current", loading)
    yield accesses


def test_a_load_reads_no_rendering_row_and_a_revision_read_reads_only_its_own(
    tmp_path: Path, rendering_rows_read: list[tuple[str, ...]]
) -> None:
    with _seeded_store(tmp_path) as (profile, operation, saved):
        catalogue = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)
        read_by_load = list(rendering_rows_read)
        wanted = saved[len(saved) // 2]
        revision = catalogue.get(wanted.calculation_revision_id)
        read_by_revision = rendering_rows_read[len(read_by_load) :]
        again = catalogue.get(wanted.calculation_revision_id)
        read_again = rendering_rows_read[len(read_by_load) + len(read_by_revision) :]

    assert wanted.rendering_snapshot is not None
    assert read_by_load == []
    assert read_by_revision == [(wanted.rendering_snapshot.rendering_digest,)]
    assert read_again == []
    assert again is revision
    assert revision == wanted


def test_a_rendering_row_whose_stored_revision_changed_refuses_the_revision_that_refers_to_it(tmp_path: Path) -> None:
    with _seeded_store(tmp_path) as (profile, operation, saved):
        changed, intact = saved[0], saved[-1]
        assert changed.rendering_snapshot is not None
        catalogue = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)
        digest = changed.rendering_snapshot.rendering_digest
        assert profile.repository.delete(_RENDERINGS.namespace, digest)
        profile.repository.apply_batch(
            (
                CalculationRevisionCatalogueRepository._rendering_body_write(
                    digest, changed.rendering_snapshot, authority=operation
                ),
            ),
            assertions=(),
        )
        read_intact = catalogue.get(intact.calculation_revision_id)
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            catalogue.get(changed.calculation_revision_id)

    assert read_intact == intact
    assert refused.value.context == {
        "reason": "rendering_snapshot_changed",
        "work_unit_id": changed.work_unit_id,
        "calculation_revision_id": changed.calculation_revision_id,
    }


def test_a_revision_read_in_its_session_stays_what_was_read_and_one_unread_refuses_after_the_session_ended(
    tmp_path: Path,
) -> None:
    with _seeded_store(tmp_path) as (profile, operation, saved):
        catalogue = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)
        read, unread = saved[0], saved[-1]
        revision = catalogue.get(read.calculation_revision_id)

    assert revision == read
    assert revision is not None
    assert revision.rendering_snapshot == read.rendering_snapshot
    with pytest.raises(StorageSessionUnavailableError):
        catalogue.get(unread.calculation_revision_id)
