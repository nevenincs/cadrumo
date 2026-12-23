"""Saved renderings stored once per profile by rendering digest, read back whole.

The calculation-revision catalogue keeps each revision's rendering as a typed
reference to one row of the rendering-snapshot namespace. These cases run the
real repository against a real encrypted store: a catalogue written before
references existed still reads and converts on its next ordinary write, every
way a referenced row can be lost or altered refuses with its own reason, and
a referenced row cannot vanish between the write's preparation and its commit.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue

from .....application.export.review_form_data import capture_review_form
from .....core.casilla_id import validated_casilla_id
from .....core.diagnostic_log import DiagnosticFormatter
from .....core.hashing import content_hash_hex
from .....core.logging import LOG_FILE_FORMAT
from .....core.period import Period, PeriodError
from .....core.secure_object_write import SecureObjectWriteUnit
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.errors import NoRevisionForPeriodError
from .....domain.calculations.registry.governed_fact_boundary import authority_context
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.calculations.registry.schema import RegistrySnapshot
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope, newest_authored_edition
from .....domain.calculations.registry.tests.distinct_generation import distinct_generation_operation
from .....domain.modelos import calculation_revision
from .....domain.modelos import calculation_revision_rendering as rendering
from .....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from .....domain.modelos.calculation_revision_rendering import (
    SAVED_RENDERING_REFERENCE_SERIALIZATION,
    CalculationRenderingSnapshot,
    SavedRenderingBody,
)
from .....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ...storage.envelope.contract import Envelope
from ...storage.errors import SecureObjectRevisionConflictError
from ...storage.master_key.active_session import current_active_bucket_session
from ...storage.secure_object_namespaces import (
    MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE,
    MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE,
)
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..modelos_calculation import CalculationRevisionCatalogueRepository
from ..modelos_work_units import WorkUnitCatalogueRepository
from .embedded_rendering_fixture import EMBEDDED_RENDERING_FIXTURE_BUCKET_ID, install_embedded_rendering_fixture
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_FIXTURE_BUCKET_ID = EMBEDDED_RENDERING_FIXTURE_BUCKET_ID
_CATALOGUE = MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
_SNAPSHOTS = MODELO_CALCULATION_RENDERING_SNAPSHOT_NAMESPACE
_REFERENCE_FORM = "rendering_digest_reference"
_CREATED_AT = datetime(2026, 4, 2, 9, 0, 0, tzinfo=UTC)
_BASE = validated_casilla_id("iva.base-imponible", surface="_BASE")


def _stored_catalogue_record(profile: TestRuntimeProfile):
    record = profile.repository.load(
        _CATALOGUE.namespace,
        _CATALOGUE.require_default_object_key(),
        expected_class=_CATALOGUE.sensitivity,
        max_supported_version=_CATALOGUE.schema_version,
    )
    assert record is not None
    return record


def _stored_renderings(profile: TestRuntimeProfile) -> list[Any]:
    stored = json.loads(_stored_catalogue_record(profile).payload)
    return [revision.get("rendering_snapshot") for revision in stored["payload"]["revisions"].values()]


def _rewrite_stored_catalogue(
    profile: TestRuntimeProfile, rewrite: Callable[[Any], None], *, compact: bool = True
) -> None:
    """Save the stored catalogue again after ``rewrite`` changed its decoded JSON in place.

    Written ``compact``, as the repository writes, every revision ``rewrite``
    leaves alone keeps its stored bytes; otherwise every revision is reformatted.
    """
    record = _stored_catalogue_record(profile)
    stored = json.loads(record.payload)
    rewrite(stored)
    payload = json.dumps(stored, separators=(",", ":"), ensure_ascii=False) if compact else json.dumps(stored, indent=1)
    profile.repository.save(
        namespace=_CATALOGUE.namespace,
        object_key=_CATALOGUE.require_default_object_key(),
        classification=_CATALOGUE.sensitivity,
        schema_version=record.schema_version,
        written_at=record.written_at,
        payload=payload.encode(),
    )


def _naming(profile: TestRuntimeProfile, digest: str) -> dict[str, str]:
    """How a refusal names the stored revisions whose rendering is ``digest``: the first, then all their units."""
    stored = json.loads(_stored_catalogue_record(profile).payload)
    first, *others = [
        revision
        for revision in stored["payload"]["revisions"].values()
        if (revision.get("rendering_snapshot") or {}).get("rendering_digest") == digest
    ]
    named = {
        "work_unit_id": str(first["work_unit_id"]),
        "calculation_revision_id": str(first["calculation_revision_id"]),
    }
    if others:
        named["work_unit_ids"] = ",".join(sorted({str(revision["work_unit_id"]) for revision in (first, *others)}))
        named["revision_count"] = str(1 + len(others))
    return named


def _fresh_load(profile: TestRuntimeProfile, operation: PinnedAuthorityOperation) -> CalculationRevisionCatalogue:
    """A new reader's catalogue with every revision read, so each is validated as it would be on its own read."""
    return _read_whole(CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation))


def _read_whole(catalogue: CalculationRevisionCatalogue) -> CalculationRevisionCatalogue:
    """``catalogue`` after reading each of its revisions, which validates every one not validated yet."""
    tuple(catalogue.values())
    return catalogue


def _refusal(
    profile: TestRuntimeProfile, operation: PinnedAuthorityOperation, *, rendered_by: str | None = None
) -> dict[str, object]:
    """How reading the catalogue refuses: reading every revision, or only those whose rendering is ``rendered_by``."""
    stored = json.loads(_stored_catalogue_record(profile).payload)["payload"]["revisions"]
    keys = [
        key
        for key, revision in stored.items()
        if rendered_by is None or (revision.get("rendering_snapshot") or {}).get("rendering_digest") == rendered_by
    ]
    assert keys
    catalogue = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)
    with pytest.raises(CalculationRevisionPersistenceError) as refused:
        for key in keys:
            catalogue.get(key)
    assert refused.value.__context__ is None
    assert refused.value.context is not None
    return dict(refused.value.context)


def _digests(catalogue: CalculationRevisionCatalogue) -> list[str]:
    return sorted(
        {revision.rendering_snapshot.rendering_digest for revision in catalogue.values() if revision.rendering_snapshot}
    )


def _sql(repository: SecureObjectRepository, statement: str, **parameters: object) -> int:
    with repository._engine.begin() as connection:
        return connection.execute(text(statement), parameters).rowcount


def _key(digest: str) -> bytes:
    return SecureObjectRepository.object_key_digest(digest)


@contextmanager
def _converted_fixture(tmp_path: Path) -> Generator[tuple[TestRuntimeProfile, PinnedAuthorityOperation, list[str]]]:
    """Yield a profile whose fixture catalogue has been rewritten once into reference form."""
    operation = published_authority_operation()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_FIXTURE_BUCKET_ID) as profile:
        install_embedded_rendering_fixture(profile)
        repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
        catalogue = repository.load(operation=operation)
        repository.save(catalogue, operation=operation)
        digests = _digests(catalogue)
        assert len(digests) == 2
        yield profile, operation, digests


def test_an_embedded_catalogue_reads_unchanged_and_converts_on_its_next_ordinary_write(tmp_path: Path) -> None:
    operation = published_authority_operation()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_FIXTURE_BUCKET_ID) as profile:
        install_embedded_rendering_fixture(profile)
        embedded = _stored_renderings(profile)
        repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
        legacy, _revision_id = repository.load_revisioned(operation=operation)
        assert _stored_renderings(profile) == embedded, "a read never rewrites the stored form"
        forms_before = {
            revision.calculation_revision_id: capture_review_form(revision, authority=operation)
            for revision in legacy.values()
        }

        repository.save(legacy, operation=operation)

        converted = _fresh_load(profile, operation)
        forms_after = {
            revision.calculation_revision_id: capture_review_form(revision, authority=operation)
            for revision in converted.values()
        }
        stored = _stored_renderings(profile)
        record = _stored_catalogue_record(profile)
        snapshot_keys = profile.repository.list_keys(_SNAPSHOTS.namespace)

    assert sum(value is None for value in embedded) == 1
    assert all("form" not in value and "registry_snapshot" in value for value in embedded if value is not None)
    assert converted == legacy
    assert [revision.calculation_revision_id for revision in converted.values()] == [
        revision.calculation_revision_id for revision in legacy.values()
    ]
    for revision in converted.values():
        before = legacy.get(revision.calculation_revision_id)
        assert before is not None
        if before.rendering_snapshot is None:
            assert revision.rendering_snapshot is None
            continue
        assert revision.rendering_snapshot is not None
        assert revision.rendering_snapshot.rendering_digest == before.rendering_snapshot.rendering_digest
        assert revision.rendering_snapshot.registry_digest == before.rendering_snapshot.registry_digest
        assert revision.rendering_snapshot.authority_generation == before.rendering_snapshot.authority_generation
    assert forms_after == forms_before
    assert sum(form is not None for form in forms_after.values()) == 3
    assert sum(value is None for value in stored) == 1
    references = [value for value in stored if value is not None]
    assert all(value["form"] == _REFERENCE_FORM and "registry_snapshot" not in value for value in references)
    assert len(snapshot_keys) == len({value["rendering_digest"] for value in references}) == 2
    assert record.namespace == _CATALOGUE.namespace
    assert record.schema_version == _CATALOGUE.schema_version


def test_a_missing_rendering_row_refuses(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        assert profile.repository.delete(_SNAPSHOTS.namespace, digests[0])
        assert _refusal(profile, operation) == {"reason": "rendering_snapshot_missing", **_naming(profile, digests[0])}


def test_a_warm_reader_refuses_once_a_referenced_row_is_gone(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        warm, _revision_id = reader.load_revisioned(operation=operation)
        assert reader.load_revisioned(operation=operation)[0] == warm
        assert profile.repository.delete(_SNAPSHOTS.namespace, digests[1])
        named = _naming(profile, digests[1])
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_whole(reader.load_revisioned(operation=operation)[0])

    assert refused.value.context == {"reason": "rendering_snapshot_missing", **named}


def test_a_tampered_rendering_row_refuses(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        row = {"ns": _SNAPSHOTS.namespace, "key": _key(digests[0])}
        select = text("SELECT payload FROM secure_objects WHERE namespace = :ns AND object_key = :key")
        with profile.repository._engine.begin() as connection:
            stored = bytes(connection.execute(select, row).scalar_one())
        # One flipped ciphertext bit: the row keeps its key and lineage columns.
        tampered = stored[:-1] + bytes([stored[-1] ^ 0x01])
        update = "UPDATE secure_objects SET payload = :payload WHERE namespace = :ns AND object_key = :key"
        assert _sql(profile.repository, update, payload=tampered, **row)
        assert _refusal(profile, operation) == {
            "reason": "rendering_snapshot_unreadable",
            **_naming(profile, digests[0]),
        }


def test_a_rendering_row_moved_under_another_digest_refuses(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        moved, displaced = digests
        assert _sql(
            profile.repository,
            "DELETE FROM secure_objects WHERE namespace = :ns AND object_key = :key",
            ns=_SNAPSHOTS.namespace,
            key=_key(displaced),
        )
        assert _sql(
            profile.repository,
            "UPDATE secure_objects SET object_key = :to WHERE namespace = :ns AND object_key = :key",
            to=_key(displaced),
            ns=_SNAPSHOTS.namespace,
            key=_key(moved),
        )
        assert _refusal(profile, operation, rendered_by=displaced) == {
            "reason": "rendering_snapshot_unreadable",
            **_naming(profile, displaced),
        }
        assert _refusal(profile, operation, rendered_by=moved) == {
            "reason": "rendering_snapshot_missing",
            **_naming(profile, moved),
        }


def test_a_validly_encrypted_body_of_another_digest_refuses(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        kept, overwritten = digests
        other = profile.repository.load(
            _SNAPSHOTS.namespace,
            kept,
            expected_class=_SNAPSHOTS.sensitivity,
            max_supported_version=_SNAPSHOTS.schema_version,
        )
        assert other is not None
        profile.repository.save(
            namespace=_SNAPSHOTS.namespace,
            object_key=overwritten,
            classification=_SNAPSHOTS.sensitivity,
            schema_version=_SNAPSHOTS.schema_version,
            written_at=other.written_at,
            payload=other.payload,
        )
        assert _refusal(profile, operation) == {
            "reason": "rendering_snapshot_digest_mismatch",
            **_naming(profile, overwritten),
        }


@pytest.mark.parametrize("stored_form", ("historical", "interim", "present"))
def test_saved_rendering_bodies_keep_their_claimed_digest_across_registry_field_additions(
    tmp_path: Path, stored_form: str, authority_operation: PinnedAuthorityOperation
) -> None:
    snapshot = authority_operation.reading_snapshot("100", filing_year=newest_authored_edition("100"), period="0A")
    original = CalculationRenderingSnapshot.capture(
        snapshot, authority_generation=authority_operation.pin().logical_generation
    )
    repository_type = CalculationRevisionCatalogueRepository
    write = repository_type._rendering_body_write(original.rendering_digest, original, authority=authority_operation)
    envelope = json.loads(write.payload)
    body = envelope["payload"]
    registry = body["registry_snapshot"]
    revisions = (registry["revision"], *registry["modelo"]["revisions"].values())
    legal = registry["legal"]
    review_flag = "operator_review_required_for_filing"
    effective_ref = "calculation_effective_legal_ref"
    for revision in revisions:
        assert revision.pop(effective_ref, None) is None
    for entry in (*revisions, *legal.values()):
        assert entry.pop(review_flag, False) is False
    legal_id = next(iter(legal))
    if stored_form == "interim":
        for revision in revisions:
            revision[effective_ref] = None
        for entry in (*revisions, *legal.values()):
            entry[review_flag] = False
    elif stored_form == "present":
        registry["revision"][effective_ref] = legal_id
        registry["revision"][review_flag] = True
        legal[legal_id][review_flag] = True

    digest = content_hash_hex(
        {"registry": registry, "labels": body["labels"], "revision_directory_ids": body["revision_directory_ids"]}
    )
    typed_body = SavedRenderingBody.model_validate_json(json.dumps(body))
    registry_digest = content_hash_hex(typed_body.registry_snapshot.model_dump(mode="json"))
    reference = original.saved_reference().model_copy(
        update={"registry_digest": registry_digest, "rendering_digest": digest}
    )

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        reader = repository_type(objects=profile.repository)
        profile.repository.apply_batch(
            (write.model_copy(update={"object_key": digest, "payload": json.dumps(envelope).encode()}),)
        )
        stored = reader._verified_rendering_bodies((digest,), authority=authority_operation, catalogue_payload=b"{}")[
            digest
        ]
        loaded = CalculationRenderingSnapshot.from_saved_body(reference, stored)
        assert loaded.registry_snapshot == typed_body.registry_snapshot
        assert loaded.rendering_digest == digest
        if stored_form == "interim":
            assert original.rendering_digest != digest
        else:
            assert stored.model_dump(mode="json") == body

        # Re-encrypt a changed legal flag under the same key to exercise the digest check after AEAD.
        legal[legal_id][review_flag] = stored_form != "present"
        profile.repository.save(
            namespace=write.namespace,
            object_key=digest,
            classification=write.classification,
            schema_version=write.schema_version,
            written_at=write.written_at,
            payload=json.dumps(envelope).encode(),
        )
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            reader._verified_rendering_bodies((digest,), authority=authority_operation, catalogue_payload=b"{}")
        assert refused.value.context == {"reason": "rendering_snapshot_digest_mismatch"}


def _profile_predicates(value: Any) -> list[dict[str, Any]]:
    """Every dumped profile predicate under ``value``: the objects holding a field, op, value and explanation."""
    if isinstance(value, dict):
        own = [value] if {"field", "op", "value", "explanation", "legal_refs"} <= value.keys() else []
        return own + [found for item in value.values() for found in _profile_predicates(item)]
    if isinstance(value, list):
        return [found for item in value for found in _profile_predicates(item)]
    return []


@pytest.mark.parametrize("stored_form", ("before_the_flag", "flag_written_at_false"))
def test_saved_rendering_bodies_keep_their_digest_whether_or_not_the_period_operations_flag_was_written(
    tmp_path: Path, stored_form: str, authority_operation: PinnedAuthorityOperation
) -> None:
    """A body saved before the flag existed, or by a build that wrote it at false, reads under its own digest."""
    snapshot = authority_operation.reading_snapshot("130", filing_year=newest_authored_edition("130"), period="1T")
    original = CalculationRenderingSnapshot.capture(
        snapshot, authority_generation=authority_operation.pin().logical_generation
    )
    repository_type = CalculationRevisionCatalogueRepository
    write = repository_type._rendering_body_write(original.rendering_digest, original, authority=authority_operation)
    envelope = json.loads(write.payload)
    body = envelope["payload"]
    registry = body["registry_snapshot"]
    predicates = _profile_predicates(registry)
    assert predicates, "the 130 snapshot must carry profile predicates for this proof to be meaningful"
    assert all("decided_by_period_operations" not in predicate for predicate in predicates)
    ordinary = original.registry_snapshot.model_dump(mode="json")
    if stored_form == "flag_written_at_false":
        for predicate in (*predicates, *_profile_predicates(ordinary)):
            predicate["decided_by_period_operations"] = False
    digest = content_hash_hex(
        {"registry": registry, "labels": body["labels"], "revision_directory_ids": body["revision_directory_ids"]}
    )
    reference = original.saved_reference().model_copy(
        update={"registry_digest": content_hash_hex(ordinary), "rendering_digest": digest}
    )

    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        reader = repository_type(objects=profile.repository)
        profile.repository.apply_batch(
            (write.model_copy(update={"object_key": digest, "payload": json.dumps(envelope).encode()}),)
        )
        stored = reader._verified_rendering_bodies((digest,), authority=authority_operation, catalogue_payload=b"{}")
        loaded = CalculationRenderingSnapshot.from_saved_body(reference, stored[digest])

    assert loaded.registry_snapshot == original.registry_snapshot
    assert loaded.rendering_digest == digest
    assert (digest == original.rendering_digest) is (stored_form == "before_the_flag")


def test_an_unknown_rendering_storage_form_refuses(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):

        def rename_form(stored: Any) -> None:
            for revision in stored["payload"]["revisions"].values():
                if revision.get("rendering_snapshot") is not None:
                    revision["rendering_snapshot"]["form"] = "rendering_digest_reference_v2"
                    return

        _rewrite_stored_catalogue(profile, rename_form)
        assert _refusal(profile, operation) == {"reason": "unknown_rendering_form"}


def test_a_referenced_row_removed_before_commit_refuses_the_whole_write(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
        current = repository.load(operation=operation)
        before = _stored_catalogue_record(profile).revision_id
        sharing = next(revision for revision in current.values() if revision.rendering_snapshot is not None)
        added = _revision_like(sharing, amount="500.00", minutes=10)
        unit = repository.to_secure_object_write_unit(
            CalculationRevisionCatalogue(revisions={**current.revisions, added.calculation_revision_id: added}),
            operation=operation,
        )
        assert sharing.rendering_snapshot is not None
        asserted = {assertion.object_key for assertion in unit.assertions}
        assert sharing.rendering_snapshot.rendering_digest in asserted
        assert [write.namespace for write in unit.writes] == [_CATALOGUE.namespace]

        assert profile.repository.delete(_SNAPSHOTS.namespace, sharing.rendering_snapshot.rendering_digest)
        with pytest.raises(SecureObjectRevisionConflictError):
            profile.repository.apply_batch(unit.writes, assertions=unit.assertions)

        assert _stored_catalogue_record(profile).revision_id == before
        assert set(digests) >= asserted


def test_two_writers_of_one_new_rendering_lose_no_revision(tmp_path: Path) -> None:
    operation = published_authority_operation()
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_FIXTURE_BUCKET_ID) as profile:
        install_embedded_rendering_fixture(profile, with_calculations=False)
        units = {
            unit.period.code: unit for unit in WorkUnitCatalogueRepository(objects=profile.repository).load().values()
        }
        snapshot = operation.snapshot("303", filing_year=2026, period="1T")
        rendering = CalculationRenderingSnapshot.capture(
            snapshot, authority_generation=operation.pin().logical_generation
        )
        first = _revision(units["1T"], snapshot, rendering, amount="100.00", minutes=1)
        second = _revision(units["1T"], snapshot, rendering, amount="200.00", minutes=2)
        writer_a = CalculationRevisionCatalogueRepository(objects=profile.repository)
        writer_b = CalculationRevisionCatalogueRepository(objects=profile.repository)
        unit_a = writer_a.to_secure_object_write_unit(
            CalculationRevisionCatalogue(revisions={first.calculation_revision_id: first}), operation=operation
        )
        unit_b = writer_b.to_secure_object_write_unit(
            CalculationRevisionCatalogue(revisions={second.calculation_revision_id: second}), operation=operation
        )
        assert [write.namespace for write in unit_a.writes] == [_CATALOGUE.namespace, _SNAPSHOTS.namespace]
        assert [write.namespace for write in unit_b.writes] == [_CATALOGUE.namespace, _SNAPSHOTS.namespace]

        profile.repository.apply_batch(unit_a.writes, assertions=unit_a.assertions)
        with pytest.raises(SecureObjectRevisionConflictError):
            profile.repository.apply_batch(unit_b.writes, assertions=unit_b.assertions)
        after_conflict = _fresh_load(profile, operation)

        current, revision_id = writer_b.load_revisioned(operation=operation)
        merged = CalculationRevisionCatalogue(revisions={**current.revisions, second.calculation_revision_id: second})
        retry = writer_b.to_secure_object_write_unit(merged, expected_revision_id=revision_id, operation=operation)
        profile.repository.apply_batch(retry.writes, assertions=retry.assertions)
        final = _fresh_load(profile, operation)
        snapshot_keys = profile.repository.list_keys(_SNAPSHOTS.namespace)

    assert [revision.calculation_revision_id for revision in after_conflict.values()] == [first.calculation_revision_id]
    assert [write.namespace for write in retry.writes] == [_CATALOGUE.namespace]
    assert {revision.calculation_revision_id for revision in final.values()} == {
        first.calculation_revision_id,
        second.calculation_revision_id,
    }
    assert final.get(first.calculation_revision_id) == first
    assert final.get(second.calculation_revision_id) == second
    assert len(snapshot_keys) == 1


def _revision(
    unit: WorkUnit,
    snapshot: RegistrySnapshot,
    rendering: CalculationRenderingSnapshot | None,
    *,
    amount: str | None,
    minutes: int,
) -> CalculationRevision:
    values = {_BASE: amount} if amount is not None else {}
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
    at = _CREATED_AT + timedelta(minutes=minutes)
    return CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=unit.work_unit_id,
        registry_snapshot_ref=snapshot.snapshot_ref,
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id=values,
        filing_instance_evidence=None,
        rendering_snapshot=rendering,
        created_at=at,
        updated_at=at,
        source_provenance=(),
    )


def _revision_like(revision: CalculationRevision, *, amount: str, minutes: int) -> CalculationRevision:
    values = {_BASE: amount}
    revision_id = derive_calculation_revision_id(
        work_unit_id=revision.work_unit_id,
        input_values_by_casilla_id=values,
        binding_overrides={},
        casilla_values={},
        source_transaction_ids=(),
        filing_instance_evidence=None,
        source_provenance=(),
        rendering_snapshot=revision.rendering_snapshot,
    )
    at = _CREATED_AT + timedelta(minutes=minutes)
    return revision.model_copy(
        update={
            "calculation_revision_id": revision_id,
            "input_values_by_casilla_id": values,
            "created_at": at,
            "updated_at": at,
        }
    )


def _rendering_with_form(
    snapshot: RegistrySnapshot, operation: PinnedAuthorityOperation
) -> CalculationRenderingSnapshot:
    """Capture the rendering a calculation saves: the snapshot joined with its separately published form."""
    layout = operation.form_layout(snapshot.modelo.id, snapshot.revision.id)
    if layout is not None:
        snapshot = snapshot.model_copy(
            update={"revision": snapshot.revision.model_copy(update={"form_layouts": (layout,)})}
        )
    return CalculationRenderingSnapshot.capture(snapshot, authority_generation=operation.pin().logical_generation)


def _calculable_coordinates(
    operation: PinnedAuthorityOperation, year: int
) -> Iterator[tuple[str, Period, RegistrySnapshot]]:
    """Yield, per modelo, the first declared period of ``year`` the registry resolves, at its reachable grade."""
    for modelo_id in operation.modelo_ids():
        selector = operation.modelo_directory(modelo_id).revisions[-1].period_selector
        periods = next((item.periods for item in selector.period_overrides if item.year == year), selector.periods)
        for code in periods:
            try:
                period = Period.from_year_and_code(year, code)
                grade = operation.reachable_authority_grade(modelo_id, filing_year=year, period=code)
                snapshot = operation.snapshot(modelo_id, filing_year=year, period=code, grade=grade)
            except (NoRevisionForPeriodError, PeriodError):
                continue
            yield modelo_id, period, snapshot
            break


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_every_supported_year_round_trips_each_saved_rendering_through_its_reference(tmp_path: Path, year: int) -> None:
    operation = published_authority_operation()
    bucket_id = "7c1d2e3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"
    units: list[WorkUnit] = []
    revisions: dict[str, CalculationRevision] = {}
    for minutes, (modelo_id, period, snapshot) in enumerate(_calculable_coordinates(operation, year)):
        rendering = _rendering_with_form(snapshot, operation)
        unit = WorkUnit(
            work_unit_id=derive_work_unit_id(
                bucket_id=bucket_id,
                modelo=modelo_id,
                filing_year=year,
                period=period,
                revision_id=snapshot.snapshot_ref.revision_id,
            ),
            bucket_id=bucket_id,
            modelo=modelo_id,
            filing_year=year,
            period=period,
            revision_id=snapshot.snapshot_ref.revision_id,
            name=f"{modelo_id}-{year}-{period.code}",
            created_at=_CREATED_AT,
            updated_at=_CREATED_AT,
        )
        units.append(unit)
        revision = _revision(unit, snapshot, rendering, amount=None, minutes=minutes)
        revisions[revision.calculation_revision_id] = revision
    catalogue = CalculationRevisionCatalogue(revisions=revisions)
    # A modelo is left out only where the registry refuses the year (before its
    # inception) or none of its periods is a work-unit period.
    assert "303" in {unit.modelo for unit in units}

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id) as profile:
        WorkUnitCatalogueRepository(objects=profile.repository).save(build_work_unit_catalogue(tuple(units)))
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(catalogue, operation=operation)
        loaded = _fresh_load(profile, operation)
        stored = _stored_renderings(profile)
        snapshot_keys = profile.repository.list_keys(_SNAPSHOTS.namespace)

    assert loaded == catalogue
    assert all(value["form"] == _REFERENCE_FORM for value in stored)
    assert len(snapshot_keys) == len(_digests(catalogue))


@contextmanager
def _decoded_bodies(monkeypatch: pytest.MonkeyPatch) -> Generator[list[bytes]]:
    """Record every stored rendering body the repository decodes, decoding it as before."""
    decoded: list[bytes] = []
    decode = CalculationRevisionCatalogueRepository._decoded_rendering_body

    def recording(payload: bytes, *, object_key: str, authority: GovernedFactSource, named: Any) -> Any:
        decoded.append(payload)
        return decode(payload, object_key=object_key, authority=authority, named=named)

    with monkeypatch.context() as patch:
        patch.setattr(CalculationRevisionCatalogueRepository, "_decoded_rendering_body", staticmethod(recording))
        yield decoded


def test_a_changed_catalogue_reuses_the_bodies_its_reader_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        with _decoded_bodies(monkeypatch) as cold:
            reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
            warm = _read_whole(reader.load_revisioned(operation=operation)[0])
        _rewrite_stored_catalogue(profile, lambda _stored: None)
        with _decoded_bodies(monkeypatch) as reread:
            changed = _read_whole(reader.load_revisioned(operation=operation)[0])

    assert len(cold) == len(digests)
    assert reread == []
    assert changed == warm


def test_readers_arriving_together_validate_the_catalogue_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    readers = 4
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        assert current_active_bucket_session() is not None
        together = threading.Barrier(readers)
        loaded: list[Any] = []

        def read() -> None:
            together.wait(timeout=30)
            repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
            loaded.append(_read_whole(repository.load_revisioned(operation=operation)[0]))

        with _decoded_bodies(monkeypatch) as decoded:
            threads = [threading.Thread(target=copy_context().run, args=(read,)) for _ in range(readers)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=120)

    assert len(loaded) == readers
    assert all(catalogue is loaded[0] for catalogue in loaded)
    assert len(decoded) == len(digests)


def test_a_changed_catalogue_still_refuses_a_verified_row_that_is_gone(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        _read_whole(reader.load_revisioned(operation=operation)[0])
        _rewrite_stored_catalogue(profile, lambda _stored: None)
        assert profile.repository.delete(_SNAPSHOTS.namespace, digests[1])
        named = _naming(profile, digests[1])
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_whole(reader.load_revisioned(operation=operation)[0])

    assert refused.value.context == {"reason": "rendering_snapshot_missing", **named}


@contextmanager
def _validated_payloads(monkeypatch: pytest.MonkeyPatch) -> Generator[list[Any]]:
    """Record the stored JSON the repository validates as a catalogue, validating it as before."""
    payloads: list[Any] = []
    validate = CalculationRevisionCatalogueRepository._validated_catalogue

    def recording(self: CalculationRevisionCatalogueRepository, payload: bytes, **arguments: Any) -> Any:
        payloads.append(json.loads(payload))
        return validate(self, payload, **arguments)

    with monkeypatch.context() as patch:
        patch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", recording)
        yield payloads


def test_a_changed_catalogue_validates_only_the_revisions_whose_json_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        warm = _read_whole(reader.load_revisioned(operation=operation)[0])
        _rewrite_stored_catalogue(profile, lambda _stored: None)
        with _validated_payloads(monkeypatch) as validated:
            unchanged = _read_whole(reader.load_revisioned(operation=operation)[0])

    assert len(warm) > 1
    # Only the envelope around the revisions is validated again.
    assert [payload["payload"]["revisions"] for payload in validated] == [{}]
    assert unchanged == warm


def test_a_work_unit_written_between_reads_leaves_the_unchanged_revisions_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=CalculationRevisionCatalogueRepository.__module__)
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        warm = _read_whole(reader.load_revisioned(operation=operation)[0])
        assert all(revision.amendment_identity is None for revision in warm.values())
        # Every calculation and every edit writes its work unit, which the validation's authorities include.
        work_units = WorkUnitCatalogueRepository(objects=profile.repository)
        renamed = tuple(unit.model_copy(update={"name": f"{unit.name} again"}) for unit in work_units.load().values())
        work_units.save(build_work_unit_catalogue(renamed))
        _rewrite_stored_catalogue(profile, lambda _stored: None)
        caplog.clear()
        with _validated_payloads(monkeypatch) as validated:
            unchanged = _read_whole(reader.load_revisioned(operation=operation)[0])

    assert len(warm) > 1
    assert [payload["payload"]["revisions"] for payload in validated] == [{}]
    assert unchanged == warm
    # The log file says how much of the catalogue the read after a write decoded.
    (logged,) = [record for record in caplog.records if record.getMessage() == "calculation_catalogue_validated"]
    fields = json.loads(DiagnosticFormatter(LOG_FILE_FORMAT).format(logged).split(" | ", 1)[1])
    assert (fields["revisions"], fields["revisions_reused"], fields["validation_held"]) == (len(warm), len(warm), True)
    assert isinstance(fields["validated_ms"], int)


def test_a_changed_revision_is_validated_again_and_refused_when_invalid(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        reader.load_revisioned(operation=operation)

        broken: dict[str, str] = {}

        def break_one_revision(stored: Any) -> None:
            revision = next(iter(stored["payload"]["revisions"].values()))
            revision["state"] = "not_a_calculation_state"
            broken.update(
                work_unit_id=revision["work_unit_id"], calculation_revision_id=revision["calculation_revision_id"]
            )

        _rewrite_stored_catalogue(profile, break_one_revision)
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_whole(reader.load_revisioned(operation=operation)[0])

    assert refused.value.context == {"reason": "invalid_payload", **broken}


def test_unchanged_revisions_under_swapped_keys_still_break_the_catalogue_key_invariant(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        reader.load_revisioned(operation=operation)

        def swap_two_keys(stored: Any) -> None:
            revisions = stored["payload"]["revisions"]
            first, second = list(revisions)[:2]
            revisions[first], revisions[second] = revisions[second], revisions[first]

        _rewrite_stored_catalogue(profile, swap_two_keys)
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_whole(reader.load_revisioned(operation=operation)[0])

    assert refused.value.context == {"reason": "invalid_payload"}


def test_a_row_rewritten_in_other_formatting_validates_every_revision_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the very bytes a revision was validated from are reused: equal JSON in other bytes is decoded again."""
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        warm = _read_whole(reader.load_revisioned(operation=operation)[0])
        _rewrite_stored_catalogue(profile, lambda _stored: None, compact=False)
        with _validated_payloads(monkeypatch) as validated:
            again = _read_whole(reader.load_revisioned(operation=operation)[0])

    # The envelope, then each revision as it is read.
    assert [set(payload["payload"]["revisions"]) for payload in validated] == [
        set(),
        *({key} for key in warm.revisions),
    ]
    assert again == warm


def test_reused_revisions_are_not_validated_again_when_merged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        warm = _read_whole(reader.load_revisioned(operation=operation)[0])
        _rewrite_stored_catalogue(profile, lambda _stored: None)
        derived: list[str] = []
        derive = calculation_revision.derive_calculation_revision_id_from_revision

        def recording(revision: CalculationRevision) -> str:
            derived.append(revision.calculation_revision_id)
            return derive(revision)

        monkeypatch.setattr(calculation_revision, "derive_calculation_revision_id_from_revision", recording)
        governed = _governed_validations(monkeypatch)
        unchanged = _read_whole(reader.load_revisioned(operation=operation)[0])

    assert unchanged == warm
    assert all(a is b for a, b in zip(unchanged.values(), warm.values(), strict=True))
    assert derived == []
    assert governed == [CalculationRevisionCatalogue]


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


@contextmanager
def _serialized_revisions(monkeypatch: pytest.MonkeyPatch) -> Generator[list[str]]:
    """Record each revision the repository serializes on its own, serializing it as before."""
    serialized: list[str] = []
    dump = CalculationRevision.model_dump_json

    def recording(revision: CalculationRevision, **options: Any) -> str:
        serialized.append(revision.calculation_revision_id)
        return dump(revision, **options)

    with monkeypatch.context() as patch:
        patch.setattr(CalculationRevision, "model_dump_json", recording)
        yield serialized


def _with_revision(
    catalogue: CalculationRevisionCatalogue, *added: CalculationRevision
) -> CalculationRevisionCatalogue:
    return CalculationRevisionCatalogue(
        revisions={**catalogue.revisions, **{revision.calculation_revision_id: revision for revision in added}}
    )


@pytest.mark.parametrize("order", ("stored", "reversed"))
def test_each_catalogue_write_is_the_whole_serialization_and_copies_only_what_it_knows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        writer = CalculationRevisionCatalogueRepository(objects=profile.repository)
        loaded, revision_id = writer.load_revisioned(operation=operation)
        first = next(iter(loaded.values()))
        added = (_revision_like(first, amount="11", minutes=61), _revision_like(first, amount="12", minutes=62))
        revisions = [*loaded.values(), *added]
        if order == "reversed":
            revisions.reverse()
        catalogue = CalculationRevisionCatalogue(revisions={item.calculation_revision_id: item for item in revisions})
        with _serialized_revisions(monkeypatch) as serialized:
            unit = writer.to_secure_object_write_unit(catalogue, expected_revision_id=revision_id, operation=operation)
        payload, written_at = _catalogue_write_payload(unit)
        assert payload == _whole_serialization(catalogue, written_at, operation)
        # Which loaded revisions are known depends on the fixture's own conversion; the new ones never are.
        assert {revision.calculation_revision_id for revision in added} <= set(serialized)
        profile.repository.apply_batch(unit.writes, assertions=unit.assertions)

        for amount, minutes in (("13", 63), ("14", 64)):
            writer = CalculationRevisionCatalogueRepository(objects=profile.repository)
            reread, revision_id = writer.load_revisioned(operation=operation)
            assert reread == catalogue
            decoded_now = {
                key for key, revision in reread.revisions.items() if revision is not catalogue.revisions[key]
            }
            catalogue = _with_revision(reread, _revision_like(first, amount=amount, minutes=minutes))
            new_key = next(key for key in catalogue.revisions if key not in reread.revisions)
            with _serialized_revisions(monkeypatch) as serialized:
                unit = writer.to_secure_object_write_unit(
                    catalogue, expected_revision_id=revision_id, operation=operation
                )
            payload, written_at = _catalogue_write_payload(unit)
            assert payload == _whole_serialization(catalogue, written_at, operation)
            # A revision decoded by this read is serialized once more; every other is copied from the row.
            assert sorted(serialized) == sorted({*decoded_now, new_key})
            assert len(serialized) < len(catalogue)
            profile.repository.apply_batch(unit.writes, assertions=unit.assertions)

        final = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)

    assert final == catalogue


def test_a_catalogue_write_without_the_row_it_replaces_serializes_every_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        writer = CalculationRevisionCatalogueRepository(objects=profile.repository)
        loaded, revision_id = writer.load_revisioned(operation=operation)
        rewritten = writer.to_secure_object_write_unit(loaded, expected_revision_id=revision_id, operation=operation)
        profile.repository.apply_batch(rewritten.writes, assertions=rewritten.assertions)
        reread, reread_revision_id = writer.load_revisioned(operation=operation)
        with _serialized_revisions(monkeypatch) as unguarded:
            unit = writer.to_secure_object_write_unit(reread, operation=operation)
        with _serialized_revisions(monkeypatch) as copies:
            copied = {key: revision.model_copy() for key, revision in reread.revisions.items()}
            same_values = CalculationRevisionCatalogue.model_construct(revisions=copied)
            guarded = writer.to_secure_object_write_unit(
                same_values, expected_revision_id=reread_revision_id, operation=operation
            )

    assert sorted(unguarded) == sorted(copies) == sorted(reread.revisions)
    payload, written_at = _catalogue_write_payload(unit)
    assert payload == _whole_serialization(reread, written_at, operation)
    payload, written_at = _catalogue_write_payload(guarded)
    assert payload == _whole_serialization(reread, written_at, operation)


def test_a_write_tells_the_next_reader_which_revisions_it_left_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .. import modelos_calculation

    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        writer = CalculationRevisionCatalogueRepository(objects=profile.repository)
        loaded, revision_id = writer.load_revisioned(operation=operation)
        added = _revision_like(next(iter(loaded.values())), amount="21", minutes=71)
        writer.save_with_secure_object_writes(
            _with_revision(loaded, added), (), expected_revision_id=revision_id, operation=operation
        )
        splits: list[bytes] = []
        split = modelos_calculation._split_catalogue

        def recording(payload: bytes) -> Any:
            splits.append(payload)
            return split(payload)

        monkeypatch.setattr(modelos_calculation, "_split_catalogue", recording)
        with _validated_payloads(monkeypatch) as validated:
            reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
            seen = _read_whole(reader.load_revisioned(operation=operation)[0])

    assert [set(payload["payload"]["revisions"]) for payload in validated] == [set(), {added.calculation_revision_id}]
    assert splits == []
    assert seen == _with_revision(loaded, added)


def test_a_revision_altered_after_a_write_is_validated_again_and_refused(tmp_path: Path) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        writer = CalculationRevisionCatalogueRepository(objects=profile.repository)
        loaded, revision_id = writer.load_revisioned(operation=operation)
        added = _revision_like(next(iter(loaded.values())), amount="31", minutes=81)
        writer.save_with_secure_object_writes(
            _with_revision(loaded, added), (), expected_revision_id=revision_id, operation=operation
        )
        reader = CalculationRevisionCatalogueRepository(objects=profile.repository)
        reader.load_revisioned(operation=operation)
        broken: dict[str, str] = {}

        def break_one_unchanged_revision(stored: Any) -> None:
            revision = next(iter(stored["payload"]["revisions"].values()))
            revision["state"] = "not_a_calculation_state"
            broken.update(
                work_unit_id=revision["work_unit_id"], calculation_revision_id=revision["calculation_revision_id"]
            )

        _rewrite_stored_catalogue(profile, break_one_unchanged_revision)
        with pytest.raises(CalculationRevisionPersistenceError) as refused:
            _read_whole(reader.load_revisioned(operation=operation)[0])

    assert broken["calculation_revision_id"] != added.calculation_revision_id
    assert refused.value.context == {"reason": "invalid_payload", **broken}


def _governed_validations(monkeypatch: pytest.MonkeyPatch) -> list[type[object]]:
    """Record the type of each model the repository validates against governed facts, validating it as before."""
    from .. import modelos_calculation

    validated: list[type[object]] = []
    validate = modelos_calculation.validate_governed_model

    def recording(instance: Any, **options: Any) -> Any:
        validated.append(type(instance))
        return validate(instance, **options)

    monkeypatch.setattr(modelos_calculation, "validate_governed_model", recording)
    return validated


def test_a_write_validates_governed_facts_only_of_revisions_not_just_read_under_its_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, _digests_stored):
        writer = CalculationRevisionCatalogueRepository(objects=profile.repository)
        loaded, revision_id = writer.load_revisioned(operation=operation)
        added = _revision_like(next(iter(loaded.values())), amount="41", minutes=91)
        catalogue = _with_revision(loaded, added)
        governed = _governed_validations(monkeypatch)
        writer.to_secure_object_write_unit(catalogue, expected_revision_id=revision_id, operation=operation)
        same_operation = list(governed)
        governed.clear()
        writer.to_secure_object_write_unit(
            catalogue, expected_revision_id=revision_id, operation=distinct_generation_operation(operation)
        )

    assert same_operation == [CalculationRevision]
    assert governed == [CalculationRevision] * len(catalogue)


def test_a_stored_payload_is_split_at_the_stored_bytes_of_each_revision() -> None:
    from ..modelos_calculation import _split_catalogue

    first = {"label": "señal añadida ü", "rows": [{"amount": "1.50"}]}
    second = {"nested": {"text": 'a "quoted" } brace', "values": [1, 2.5, None, True]}}
    first_json = json.dumps(first, ensure_ascii=False, separators=(",", ":"))
    second_json = json.dumps(second, indent=1)
    head = '{"schema_version":4,"written_at":"2026-04-02T09:00:00Z","payload":{"revisions":{'
    payload = f'{head}"first":{first_json}, "second" :\n{second_json}}}}},"encryption":null}}'.encode()

    split = _split_catalogue(payload)

    assert split is not None
    assert split.keys == ("first", "second")
    assert (split.revision_json("first"), split.revision_json("second")) == (first_json, second_json)
    assert dict(split.fingerprints) == {
        "first": hashlib.sha256(first_json.encode()).hexdigest(),
        "second": hashlib.sha256(second_json.encode()).hexdigest(),
    }
    assert json.loads(split.without({"first"})) == {
        "schema_version": 4,
        "written_at": "2026-04-02T09:00:00Z",
        "payload": {"revisions": {"second": second}},
        "encryption": None,
    }


@pytest.mark.parametrize(
    "payload",
    (
        b'{"payload":{"revisions":{"a":{},"a":{}}}}',
        b'{"payload":{"revisions":{"a":[]}}}',
        b'{"payload":{"revisions":{"a":{}}},"payload":{"revisions":{}}}',
        b'{"payload":{"revisions":{"a":{}},"other":1}}',
        b'{"payload":{"revisions":{"a":{}}}} trailing',
        b'{"payload":{"revisions":{"a":{}}}',
        b'{"payload":{"revisions":{"a":{},}}}',
        b'["payload"]',
        b"\xff",
    ),
)
def test_a_payload_whose_revisions_cannot_all_be_located_is_not_split(payload: bytes) -> None:
    from ..modelos_calculation import _split_catalogue

    assert _split_catalogue(payload) is None


def test_a_stored_body_is_cut_at_the_stored_bytes_of_each_snapshot_member() -> None:
    from ..modelos_calculation import _cut_rendering_body

    legal = {"note": 'a "quoted" } brace ü', "values": [1, 2.5, None, True]}
    legal_json = json.dumps(legal, indent=1)
    head = '{"schema_version":1,"written_at":"2026-04-02T09:00:00Z","classification":"x","payload":{'
    payload = (
        f'{head}"labels":[],"registry_snapshot" : {{"period":"1T", "legal":\n{legal_json} }}}},"encryption":null}}'
    )

    cut = _cut_rendering_body(payload.encode(), authority=published_authority_operation())

    assert cut is not None
    substitute, saved = cut
    assert json.loads(substitute) == {
        "schema_version": 1,
        "written_at": "2026-04-02T09:00:00Z",
        "classification": "x",
        "payload": {"labels": [], "registry_snapshot": None},
        "encryption": None,
    }
    assert dict(saved.members) == {"period": '"1T"', "legal": legal_json}
    assert json.loads(saved.text) == {"period": "1T", "legal": legal}
    # A member equal to one an earlier read left held is found by its characters and carries its digest.
    assert all(
        digest == hashlib.sha256(saved.members[name].encode()).hexdigest() for name, digest in saved.digests.items()
    )


@pytest.mark.parametrize(
    "payload",
    (
        b'{"payload":{"registry_snapshot":{"a":1,"a":2}}}',
        b'{"payload":{"registry_snapshot":{"a":1},"registry_snapshot":{"a":1}}}',
        b'{"payload":{"registry_snapshot":{"a":1}},"payload":{"registry_snapshot":{"a":1}}}',
        b'{"payload":{"registry_snapshot":null}}',
        b'{"payload":{"registry_snapshot":["a"]}}',
        b'{"payload":{"labels":[]}}',
        b'{"other":{"registry_snapshot":{"a":1}}}',
        b'{"payload":{"registry_snapshot":{"a":1,}}}',
        b'{"payload":{"registry_snapshot":{"a":1}}} trailing',
        b'{"payload":{"registry_snapshot":{"a":1}}',
        b'["payload"]',
        b"\xff",
    ),
)
def test_a_body_whose_snapshot_cannot_be_cut_exactly_is_read_as_stored(payload: bytes) -> None:
    from ..modelos_calculation import _cut_rendering_body

    assert _cut_rendering_body(payload, authority=published_authority_operation()) is None


def _counted_snapshot_members(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Count each snapshot member the memo parses and validates, through the real field validators."""
    counts: Counter[str] = Counter()
    fields = rendering._SnapshotFieldValidators()

    class _Counted:
        def __init__(self, name: str) -> None:
            self._validator = fields.validator(name)
            self._name = name

        def validate_json(self, data: str | bytes, **options: Any) -> Any:
            counts[self._name] += 1
            assert self._validator is not None
            return self._validator.validate_json(data, **options)

        def get_default_value(self, **options: Any) -> Any:
            assert self._validator is not None
            return self._validator.get_default_value(**options)

    class _CountedFields:
        def validator(self, name: str) -> _Counted | None:
            return None if fields.validator(name) is None else _Counted(name)

    monkeypatch.setattr(rendering, "_SNAPSHOT_FIELDS", _CountedFields())
    return counts


def _rewrite_stored_body(profile: TestRuntimeProfile, digest: str, rewrite: Callable[[Any], str]) -> None:
    """Store the rendering row of ``digest`` again as ``rewrite`` encodes its decoded envelope."""
    record = profile.repository.load(
        _SNAPSHOTS.namespace,
        digest,
        expected_class=_SNAPSHOTS.sensitivity,
        max_supported_version=_SNAPSHOTS.schema_version,
    )
    assert record is not None
    profile.repository.save(
        namespace=_SNAPSHOTS.namespace,
        object_key=digest,
        classification=_SNAPSHOTS.sensitivity,
        schema_version=record.schema_version,
        written_at=record.written_at,
        payload=rewrite(json.loads(record.payload)).encode(),
    )


def _stored_body(profile: TestRuntimeProfile, digest: str) -> bytes:
    record = profile.repository.load(
        _SNAPSHOTS.namespace,
        digest,
        expected_class=_SNAPSHOTS.sensitivity,
        max_supported_version=_SNAPSHOTS.schema_version,
    )
    assert record is not None
    return record.payload


def test_a_body_stored_again_with_the_same_bytes_parses_none_of_its_snapshot_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        first = _fresh_load(profile, operation)
        stored = _stored_body(profile, digests[0])
        _rewrite_stored_body(profile, digests[0], lambda _envelope: stored.decode())
        counts = _counted_snapshot_members(monkeypatch)

        again = _fresh_load(profile, operation)

    assert again == first
    assert sum(counts.values()) == 0
    snapshots = [
        (revision.rendering_snapshot.registry_snapshot, other.rendering_snapshot.registry_snapshot)
        for revision, other in zip(first.values(), again.values(), strict=True)
        if revision.rendering_snapshot is not None and other.rendering_snapshot is not None
    ]
    assert snapshots
    assert all(held is read for held, read in snapshots)


def test_a_body_stored_again_in_other_formatting_validates_again_each_member_written_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _converted_fixture(tmp_path) as (profile, operation, digests):
        first = _fresh_load(profile, operation)
        members = json.loads(_stored_body(profile, digests[0]))["payload"]["registry_snapshot"]
        _rewrite_stored_body(profile, digests[0], lambda envelope: json.dumps(envelope, indent=2))
        counts = _counted_snapshot_members(monkeypatch)

        again = _fresh_load(profile, operation)

    # A scalar, an empty container or a plain ASCII string is written alike in either formatting.
    changed = [
        name
        for name, value in members.items()
        if json.dumps(value, indent=2) != json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    ]
    assert again == first
    assert changed
    assert counts == Counter(dict.fromkeys(changed, 1))


def _altered_modelo_id(snapshot: dict[str, Any]) -> None:
    snapshot["modelo"]["id"] = 303


def _altered_source_hash(snapshot: dict[str, Any]) -> None:
    source = next(iter(snapshot["sources"].values()))
    source["sha256"] = "0" * 64 if source.get("sha256") != "0" * 64 else "1" * 64


@pytest.mark.parametrize(
    ("alter", "reason"),
    ((_altered_modelo_id, "invalid_payload"), (_altered_source_hash, "rendering_snapshot_digest_mismatch")),
)
def test_a_body_member_altered_among_held_ones_refuses(
    tmp_path: Path, alter: Callable[[dict[str, Any]], None], reason: str
) -> None:
    def altered(envelope: Any) -> str:
        alter(envelope["payload"]["registry_snapshot"])
        return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)

    with _converted_fixture(tmp_path) as (profile, operation, digests):
        _fresh_load(profile, operation)
        _rewrite_stored_body(profile, digests[0], altered)
        assert _refusal(profile, operation) == {"reason": reason, **_naming(profile, digests[0])}
