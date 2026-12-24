"""A lazily read catalogue reads, and a write after it writes, only what its revisions need.

A store holds revisions of several work units over several rendering bodies. A
write that inserts one revision after reading none decodes no stored revision;
every other revision's stored JSON and rendering reference are byte for byte
what they were, and a later read of every revision yields what was saved. A
stored revision that no longer validates does not stop such a write and still
refuses when read, its bytes unchanged; a revision whose parent work unit is
gone refuses the write as it did when every revision was decoded.

Only a rectificativa is validated against the filing records and the
justificantes, and only a revision whose stored JSON states an amendment can be
one: a read of a store holding none reads neither, and a read of a store whose
revision states one reads both and still refuses that revision when it is read.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue

from .....core.casilla_id import validated_casilla_id
from .....core.period import Period
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.schema_references import RegistrySnapshotRef
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.modelos.calculation_repository import (
    CalculationRevisionPersistenceError,
    upsert_calculation_revision,
)
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from .....domain.modelos.calculation_revision_rendering import CalculationRenderingSnapshot
from .....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ...storage.errors import SecureObjectRevisionConflictError
from ...storage.secure_object_namespaces import MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..justificante import JustificanteRepository
from ..modelos_calculation import CalculationRevisionCatalogueRepository, _split_catalogue, _SplitCatalogue
from ..modelos_filing import ModeloRecordCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from .calculation_catalogue_tamper_support import rewrite_stored_revision_catalogue
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET_ID = "5d0c8b7a-6e5f-4a3b-9c2d-1e0f9a8b7c6e"
_CATALOGUE = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
_MODELO = "303"
_UNITS = 4
_PER_UNIT = 3
_BASE = validated_casilla_id("iva.base-imponible", surface="_BASE")


def _created_at() -> datetime:
    return datetime(filing_year_envelope().horizon, 4, 2, 9, 0, 0, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class _Store:
    profile: TestRuntimeProfile
    operation: PinnedAuthorityOperation
    units: tuple[WorkUnit, ...]
    saved: CalculationRevisionCatalogue
    added: CalculationRevision
    """A revision of the first unit the store does not hold yet."""

    def reader(self) -> CalculationRevisionCatalogueRepository:
        return CalculationRevisionCatalogueRepository(objects=self.profile.repository)

    def stored(self) -> _SplitCatalogue:
        record = self.profile.repository.load(
            _CATALOGUE.namespace,
            _CATALOGUE.require_default_object_key(),
            expected_class=_CATALOGUE.sensitivity,
            max_supported_version=_CATALOGUE.schema_version,
        )
        assert record is not None
        split = _split_catalogue(record.payload)
        assert split is not None
        return split

    def write_added(self) -> None:
        """Read the catalogue, read no revision, insert ``added`` and commit the write."""
        repository = self.reader()
        catalogue, revision_id = repository.load_revisioned(operation=self.operation)
        changed = upsert_calculation_revision(catalogue, self.added, authority=self.operation)
        unit = repository.to_secure_object_write_unit(
            changed, expected_revision_id=revision_id, operation=self.operation
        )
        self.profile.repository.apply_batch(unit.writes, assertions=unit.assertions)


def _rendering(
    operation: PinnedAuthorityOperation, period: Period
) -> tuple[CalculationRenderingSnapshot, RegistrySnapshotRef]:
    snapshot = operation.snapshot(_MODELO, filing_year=period.filing_year, period=period.code)
    layout = operation.form_layout(snapshot.modelo.id, snapshot.revision.id)
    if layout is not None:
        snapshot = snapshot.model_copy(
            update={"revision": snapshot.revision.model_copy(update={"form_layouts": (layout,)})}
        )
    return CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation), (
        snapshot.snapshot_ref
    )


def _revision(
    unit: WorkUnit,
    rendering: CalculationRenderingSnapshot,
    snapshot_ref: RegistrySnapshotRef,
    amount: str,
    minutes: int,
) -> CalculationRevision:
    values = {_BASE: amount}
    at = _created_at() + timedelta(minutes=minutes)
    return CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id=unit.work_unit_id,
            input_values_by_casilla_id=values,
            binding_overrides={},
            casilla_values={},
            source_transaction_ids=(),
            filing_instance_evidence=None,
            source_provenance=(),
            rendering_snapshot=rendering,
        ),
        work_unit_id=unit.work_unit_id,
        registry_snapshot_ref=snapshot_ref,
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id=values,
        filing_instance_evidence=None,
        rendering_snapshot=rendering,
        created_at=at,
        updated_at=at,
        source_provenance=(),
    )


@contextmanager
def _seeded_store(tmp_path: Path) -> Generator[_Store]:
    operation = published_authority_operation()
    year = filing_year_envelope().horizon
    selector = operation.modelo_directory(_MODELO).revisions[-1].period_selector
    units: list[WorkUnit] = []
    revisions: dict[str, CalculationRevision] = {}
    added: CalculationRevision | None = None
    for code in selector.periods[:_UNITS]:
        period = Period.from_year_and_code(year, code)
        rendering, snapshot_ref = _rendering(operation, period)
        unit = WorkUnit(
            work_unit_id=derive_work_unit_id(
                bucket_id=_BUCKET_ID,
                modelo=_MODELO,
                filing_year=year,
                period=period,
                revision_id=snapshot_ref.revision_id,
            ),
            bucket_id=_BUCKET_ID,
            modelo=_MODELO,
            filing_year=year,
            period=period,
            revision_id=snapshot_ref.revision_id,
            name=f"{_MODELO}-{code}",
            created_at=_created_at(),
            updated_at=_created_at(),
        )
        units.append(unit)
        for index in range(_PER_UNIT):
            revision = _revision(unit, rendering, snapshot_ref, f"{index + 1}00.00", index)
            revisions[revision.calculation_revision_id] = revision
        if added is None:
            added = _revision(unit, rendering, snapshot_ref, "999.00", 60)
    assert added is not None
    saved = CalculationRevisionCatalogue(revisions=revisions)
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        WorkUnitCatalogueRepository(objects=profile.repository).save(build_work_unit_catalogue(tuple(units)))
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(saved, operation=operation)
        yield _Store(profile=profile, operation=operation, units=tuple(units), saved=saved, added=added)


@pytest.fixture
def decoded(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counter[str]]:
    """Record each stored revision the repository decodes, decoding it as before."""
    seen: Counter[str] = Counter()
    validate = CalculationRevisionCatalogueRepository._validated_catalogue

    def validating(self: CalculationRevisionCatalogueRepository, payload: bytes, **arguments: Any) -> Any:
        seen.update(json.loads(payload)["payload"]["revisions"].keys())
        return validate(self, payload, **arguments)

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", validating)
    yield seen


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[None]]:
    """Record each time a repository fetches and decrypts the catalogue row, fetching it as before."""
    fetches: list[None] = []
    fetch = CalculationRevisionCatalogueRepository._stored_record

    def fetching(self: CalculationRevisionCatalogueRepository) -> Any:
        fetches.append(None)
        return fetch(self)

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_stored_record", fetching)
    yield fetches


def _break_revision(store: _Store, key: str) -> None:
    def break_it(envelope: dict[str, Any]) -> None:
        envelope["payload"]["revisions"][key]["state"] = "not_a_calculation_state"

    rewrite_stored_revision_catalogue(store.profile.repository, break_it)


def _dumps(revisions: tuple[CalculationRevision, ...]) -> list[dict[str, Any]]:
    return [revision.model_dump(mode="json", context={"secure_calculation_revision": True}) for revision in revisions]


def test_a_write_inserting_one_revision_decodes_none_and_carries_every_other_byte_for_byte(
    tmp_path: Path, decoded: Counter[str]
) -> None:
    with _seeded_store(tmp_path) as store:
        before = store.stored()
        store.write_added()
        decoded_by_the_write = Counter(decoded)
        after = store.stored()
        read_back = tuple(store.reader().load(operation=store.operation).values())

    assert decoded_by_the_write == Counter()
    assert list(after.keys) == [*before.keys, store.added.calculation_revision_id]
    for key in before.keys:
        assert after.revision_json(key) == before.revision_json(key)
        assert after.layout.renderings[key] == before.layout.renderings[key]
    assert _dumps(read_back) == _dumps((*store.saved.values(), store.added))


def test_a_stored_revision_that_no_longer_validates_does_not_stop_the_write_and_still_refuses_when_read(
    tmp_path: Path,
) -> None:
    with _seeded_store(tmp_path) as store:
        broken_key, intact_key = list(store.saved.revisions)[-2:]
        _break_revision(store, broken_key)
        before = store.stored()
        store.write_added()
        after = store.stored()
        catalogue = store.reader().load(operation=store.operation)
        intact = catalogue.get(intact_key)
        added = catalogue.get(store.added.calculation_revision_id)
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            catalogue.get(broken_key)

    assert after.revision_json(broken_key) == before.revision_json(broken_key)
    assert intact == store.saved.get(intact_key)
    assert added == store.added
    assert refused.value.context == {
        "reason": "invalid_payload",
        "work_unit_id": store.saved.revisions[broken_key].work_unit_id,
        "calculation_revision_id": broken_key,
    }


def test_a_carried_revision_whose_parent_work_unit_is_gone_refuses_the_write(tmp_path: Path) -> None:
    with _seeded_store(tmp_path) as store:
        orphaned = store.units[-1]
        WorkUnitCatalogueRepository(objects=store.profile.repository).save(
            build_work_unit_catalogue(tuple(unit for unit in store.units if unit is not orphaned))
        )
        before = store.stored()
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            store.write_added()
        after = store.stored()

    context = refused.value.context
    assert context is not None
    assert context["reason"] == "missing_parent_work_unit"
    assert context["work_unit_id"] == orphaned.work_unit_id
    assert after.text == before.text


@pytest.fixture
def authorities_read(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counter[str]]:
    """Count each read of the filing catalogue and of the justificantes, reading them as before."""
    seen: Counter[str] = Counter()
    load_filings = ModeloRecordCatalogueRepository.load
    iter_justificantes = JustificanteRepository.iter_justificantes

    def loading(self: ModeloRecordCatalogueRepository, *args: Any, **arguments: Any) -> Any:
        seen["filing_catalogue"] += 1
        return load_filings(self, *args, **arguments)

    def iterating(self: JustificanteRepository) -> Any:
        seen["justificantes"] += 1
        return iter_justificantes(self)

    monkeypatch.setattr(ModeloRecordCatalogueRepository, "load", loading)
    monkeypatch.setattr(JustificanteRepository, "iter_justificantes", iterating)
    yield seen


def test_a_read_of_revisions_stating_no_amendment_reads_no_filing_record_or_justificante(
    tmp_path: Path, authorities_read: Counter[str]
) -> None:
    with _seeded_store(tmp_path) as store:
        catalogue = store.reader().load(operation=store.operation)
        read = tuple(catalogue.values())

    assert authorities_read == Counter()
    assert _dumps(read) == _dumps(tuple(store.saved.values()))


def test_a_stored_revision_stating_an_amendment_has_the_read_take_the_authorities_and_refuses_when_read(
    tmp_path: Path, authorities_read: Counter[str]
) -> None:
    with _seeded_store(tmp_path) as store:
        amended_key, intact_key = list(store.saved.revisions)[:2]

        def state_an_amendment(envelope: dict[str, Any]) -> None:
            envelope["payload"]["revisions"][amended_key]["amendment_identity"] = {
                "kind": "rectificativa",
                "amends_filing_record_id": "f" * 64,
                "m303_rectificativa_motive": None,
            }

        rewrite_stored_revision_catalogue(store.profile.repository, state_an_amendment)
        catalogue = store.reader().load(operation=store.operation)
        intact = catalogue.get(intact_key)
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            catalogue.get(amended_key)

    assert authorities_read == Counter({"filing_catalogue": 1, "justificantes": 1})
    assert intact == store.saved.get(intact_key)
    assert refused.value.context == {
        "reason": "invalid_payload",
        "work_unit_id": store.saved.revisions[amended_key].work_unit_id,
        "calculation_revision_id": amended_key,
    }


def test_one_repository_fetches_an_unmoved_row_once_and_its_write_carries_every_other_revision_byte_for_byte(
    tmp_path: Path, decoded: Counter[str], fetched: list[None]
) -> None:
    with _seeded_store(tmp_path) as store:
        before = store.stored()
        repository = store.reader()
        first = repository.load(operation=store.operation)
        again = repository.load(operation=store.operation)
        catalogue, revision_id = repository.load_revisioned(operation=store.operation)
        fetches = len(fetched)
        unit = repository.to_secure_object_write_unit(
            upsert_calculation_revision(catalogue, store.added, authority=store.operation),
            expected_revision_id=revision_id,
            operation=store.operation,
        )
        store.profile.repository.apply_batch(unit.writes, assertions=unit.assertions)
        decoded_by_the_write = Counter(decoded)
        after = store.stored()
        read_back = tuple(store.reader().load(operation=store.operation).values())

    assert fetches == 1
    assert list(first.revisions) == list(again.revisions) == list(catalogue.revisions) == list(store.saved.revisions)
    assert decoded_by_the_write == Counter()
    assert list(after.keys) == [*before.keys, store.added.calculation_revision_id]
    for key in before.keys:
        assert after.revision_json(key) == before.revision_json(key)
        assert after.layout.renderings[key] == before.layout.renderings[key]
    assert _dumps(read_back) == _dumps((*store.saved.values(), store.added))


def test_a_row_another_writer_moved_between_two_reads_of_one_repository_is_fetched_again(
    tmp_path: Path, fetched: list[None]
) -> None:
    with _seeded_store(tmp_path) as store:
        repository = store.reader()
        first, first_revision_id = repository.load_revisioned(operation=store.operation)
        store.write_added()
        fetched.clear()
        second, second_revision_id = repository.load_revisioned(operation=store.operation)
        fetches = len(fetched)
        added = second.get(store.added.calculation_revision_id)

    assert fetches == 1
    assert store.added.calculation_revision_id not in first.revisions
    assert second_revision_id != first_revision_id
    assert added == store.added


def test_a_row_moved_after_the_last_read_of_a_repository_still_refuses_the_write_descending_from_that_read(
    tmp_path: Path,
) -> None:
    with _seeded_store(tmp_path) as store:
        repository = store.reader()
        repository.load(operation=store.operation)
        catalogue, revision_id = repository.load_revisioned(operation=store.operation)
        store.write_added()
        before = store.stored()
        unit = repository.to_secure_object_write_unit(
            upsert_calculation_revision(catalogue, store.added, authority=store.operation),
            expected_revision_id=revision_id,
            operation=store.operation,
        )
        with pytest.raises(SecureObjectRevisionConflictError):
            store.profile.repository.apply_batch(unit.writes, assertions=unit.assertions)
        after = store.stored()

    assert list(after.keys) == list(before.keys)
    for key in before.keys:
        assert after.revision_json(key) == before.revision_json(key)
