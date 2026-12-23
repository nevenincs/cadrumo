"""A loaded calculation catalogue validates each revision the first time it is read.

A store holds revisions of several work units over several rendering bodies. A
load answers which revisions exist without decoding any; reading one decodes
that revision and the one body it renders from; a stored revision that no
longer validates refuses whoever reads it, with the refusal a whole read gives,
while every other revision still reads; reading every revision yields what was
saved; and a write after such a load writes the bytes a whole serialization of
the written catalogue gives.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue

from .....core.casilla_id import validated_casilla_id
from .....core.period import Period
from .....core.secure_object_write import SecureObjectWriteUnit
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_boundary import authority_context
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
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
from .....domain.modelos.calculation_revision_rendering import (
    SAVED_RENDERING_REFERENCE_SERIALIZATION,
    CalculationRenderingSnapshot,
)
from .....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ...storage.envelope.contract import Envelope
from ...storage.secure_object_namespaces import MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from .calculation_catalogue_tamper_support import rewrite_stored_revision_catalogue
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET_ID = "5d0c8b7a-6e5f-4a3b-9c2d-1e0f9a8b7c6d"
_CATALOGUE = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
_MODELO = "303"
_UNITS = 4
_PER_UNIT = 3
_BASE = validated_casilla_id("iva.base-imponible", surface="_BASE")


def _created_at() -> datetime:
    """When the seeded work was created: early in the newest authored filing year."""
    return datetime(filing_year_envelope().horizon, 4, 2, 9, 0, 0, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class _Store:
    profile: TestRuntimeProfile
    operation: PinnedAuthorityOperation
    saved: CalculationRevisionCatalogue

    def reader(self) -> CalculationRevisionCatalogueRepository:
        return CalculationRevisionCatalogueRepository(objects=self.profile.repository)

    def stored_payload(self) -> bytes:
        record = self.profile.repository.load(
            _CATALOGUE.namespace,
            _CATALOGUE.require_default_object_key(),
            expected_class=_CATALOGUE.sensitivity,
            max_supported_version=_CATALOGUE.schema_version,
        )
        assert record is not None
        return record.payload


@dataclass(slots=True)
class _Decoded:
    """The stored revisions the repository validated, by key, and the rendering bodies it decoded."""

    revisions: Counter[str] = field(default_factory=Counter)
    bodies: int = 0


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
    rendering: CalculationRenderingSnapshot | None,
    snapshot_ref: RegistrySnapshotRef,
    amount: str,
    *,
    minutes: int,
) -> CalculationRevision:
    values = {_BASE: amount}
    revision_id = derive_calculation_revision_id(
        work_unit_id=unit.work_unit_id,
        input_values_by_casilla_id=values,
        binding_overrides={},
        casilla_values={},
        source_transaction_ids=(),
        filing_instance_evidence=None,
        source_provenance=(),
        rendering_snapshot=rendering,
    )
    at = _created_at() + timedelta(minutes=minutes)
    return CalculationRevision(
        calculation_revision_id=revision_id,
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


def _rendering_digest(revision: CalculationRevision) -> str:
    assert revision.rendering_snapshot is not None
    return revision.rendering_snapshot.rendering_digest


@contextmanager
def _seeded_store(tmp_path: Path) -> Generator[_Store]:
    """A store of several revisions in each of several work units, each unit's over its own rendering body."""
    operation = published_authority_operation()
    year = filing_year_envelope().horizon
    selector = operation.modelo_directory(_MODELO).revisions[-1].period_selector
    units: list[WorkUnit] = []
    revisions: dict[str, CalculationRevision] = {}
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
            revision = _revision(unit, rendering, snapshot_ref, f"{index + 1}00.00", minutes=index)
            revisions[revision.calculation_revision_id] = revision
    saved = CalculationRevisionCatalogue(revisions=revisions)
    assert len({_rendering_digest(revision) for revision in saved.values()}) == _UNITS
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        WorkUnitCatalogueRepository(objects=profile.repository).save(build_work_unit_catalogue(tuple(units)))
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(saved, operation=operation)
        yield _Store(profile=profile, operation=operation, saved=saved)


@pytest.fixture
def decoded(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Decoded]:
    """Record each stored revision and rendering body the repository decodes, decoding it as before."""
    seen = _Decoded()
    validate = CalculationRevisionCatalogueRepository._validated_catalogue
    decode_body = CalculationRevisionCatalogueRepository._decoded_rendering_body

    def validating(self: CalculationRevisionCatalogueRepository, payload: bytes, **arguments: Any) -> Any:
        seen.revisions.update(json.loads(payload)["payload"]["revisions"].keys())
        return validate(self, payload, **arguments)

    def decoding_body(payload: bytes, *, object_key: str, authority: GovernedFactSource, named: Any) -> Any:
        seen.bodies += 1
        return decode_body(payload, object_key=object_key, authority=authority, named=named)

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", validating)
    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_decoded_rendering_body", staticmethod(decoding_body))
    yield seen


def _break_revision(store: _Store, key: str) -> dict[str, str]:
    """Store ``key``'s revision again with a state no revision has, naming it as a refusal names it."""
    stored: dict[str, str] = {}

    def break_it(envelope: dict[str, Any]) -> None:
        revision = envelope["payload"]["revisions"][key]
        revision["state"] = "not_a_calculation_state"
        stored.update(
            work_unit_id=revision["work_unit_id"], calculation_revision_id=revision["calculation_revision_id"]
        )

    rewrite_stored_revision_catalogue(store.profile.repository, break_it)
    return stored


def _dumps(revisions: Iterable[CalculationRevision]) -> list[dict[str, Any]]:
    return [revision.model_dump(mode="json", context={"secure_calculation_revision": True}) for revision in revisions]


def test_reading_one_revision_decodes_that_revision_and_the_one_body_it_renders_from(
    tmp_path: Path, decoded: _Decoded
) -> None:
    with _seeded_store(tmp_path) as store:
        wanted = next(iter(store.saved.revisions))
        catalogue = store.reader().load(operation=store.operation)
        revision = catalogue.get(wanted)

    assert len(store.saved) == _UNITS * _PER_UNIT
    assert revision == store.saved.get(wanted)
    assert set(decoded.revisions) == {wanted}
    assert decoded.bodies == 1


def test_membership_and_length_decode_nothing(tmp_path: Path, decoded: _Decoded) -> None:
    with _seeded_store(tmp_path) as store:
        before = store.stored_payload()
        catalogue = store.reader().load(operation=store.operation)
        known = [key in catalogue for key in store.saved.revisions]
        absent = "0" * 64 in catalogue
        counted = len(catalogue)
        keys = list(catalogue.revisions)
        after = store.stored_payload()

    assert all(known)
    assert not absent
    assert counted == len(store.saved)
    assert keys == list(store.saved.revisions)
    assert decoded.revisions == Counter()
    assert decoded.bodies == 0
    assert after == before


def test_a_revision_that_no_longer_validates_refuses_when_read_while_another_still_reads(tmp_path: Path) -> None:
    with _seeded_store(tmp_path) as store:
        broken_key, intact_key = list(store.saved.revisions)[:2]
        named = _break_revision(store, broken_key)
        catalogue = store.reader().load(operation=store.operation)
        intact = catalogue.get(intact_key)
        refusals = []
        for _attempt in range(2):
            with pytest.raises(CalculationRevisionPersistenceError) as refused:
                catalogue.get(broken_key)
            refusals.append(refused.value)

    assert intact == store.saved.get(intact_key)
    for refusal in refusals:
        assert refusal.__context__ is None
        assert refusal.context == {"reason": "invalid_payload", **named}


def test_reading_every_revision_yields_what_was_saved_and_refuses_at_the_broken_one(tmp_path: Path) -> None:
    with _seeded_store(tmp_path) as store:
        whole = store.reader().load(operation=store.operation)
        read = _dumps(whole.values())
        work_unit_id = next(iter(store.saved.values())).work_unit_id
        one_unit = whole.for_work_unit(work_unit_id)
        broken_key = list(store.saved.revisions)[-1]
        named = _break_revision(store, broken_key)
        catalogue = store.reader().load(operation=store.operation)
        reached: list[str] = []
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            reached.extend(revision.calculation_revision_id for revision in catalogue.values())

    assert read == _dumps(store.saved.values())
    assert _dumps(one_unit) == _dumps(store.saved.for_work_unit(work_unit_id))
    assert len(one_unit) == _PER_UNIT
    assert reached == list(store.saved.revisions)[:-1]
    assert refused.value.context == {"reason": "invalid_payload", **named}


def _catalogue_write_payload(unit: SecureObjectWriteUnit) -> tuple[bytes, datetime]:
    (write,) = [write for write in unit.writes if write.namespace == _CATALOGUE.namespace]
    return write.payload, write.written_at


def _whole_serialization(
    catalogue: CalculationRevisionCatalogue, written_at: datetime, operation: PinnedAuthorityOperation
) -> bytes:
    """The catalogue row's bytes as one serialization of the whole envelope writes them."""
    envelope = Envelope[CalculationRevisionCatalogue](
        schema_version=_CATALOGUE.schema_version,
        written_at=written_at,
        classification=_CATALOGUE.sensitivity,
        payload=catalogue,
    )
    context = {
        **authority_context(operation),
        "secure_calculation_revision": True,
        SAVED_RENDERING_REFERENCE_SERIALIZATION: True,
    }
    return envelope.model_dump_json(context=context).encode()


def test_a_write_after_reading_one_revision_writes_what_a_write_after_reading_all_writes(
    tmp_path: Path, decoded: _Decoded
) -> None:
    with _seeded_store(tmp_path) as store:
        first = next(iter(store.saved.values()))
        added = _revision(
            WorkUnitCatalogueRepository(objects=store.profile.repository).load().work_units[first.work_unit_id],
            first.rendering_snapshot,
            first.registry_snapshot_ref,
            "999.00",
            minutes=60,
        )
        written: list[tuple[CalculationRevisionCatalogue, bytes, datetime]] = []
        for read_all in (False, True):
            reader = store.reader()
            catalogue, revision_id = reader.load_revisioned(operation=store.operation)
            catalogue.get(first.calculation_revision_id)
            if read_all:
                tuple(catalogue.values())
            else:
                assert set(decoded.revisions) == {first.calculation_revision_id}
            changed = upsert_calculation_revision(catalogue, added, authority=store.operation)
            unit = reader.to_secure_object_write_unit(
                changed, expected_revision_id=revision_id, operation=store.operation
            )
            written.append((changed, *_catalogue_write_payload(unit)))

    (one_read, one_payload, one_at), (all_read, all_payload, all_at) = written
    assert one_payload == _whole_serialization(one_read, one_at, store.operation)
    assert all_payload == _whole_serialization(all_read, all_at, store.operation)
    assert _whole_serialization(one_read, one_at, store.operation) == _whole_serialization(
        all_read, one_at, store.operation
    )
