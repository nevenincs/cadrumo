"""Stored-data migration rekeying persisted relation overrides onto binding ids.

Every fixture value here is synthetic: an invented bucket uuid, a fabricated
work unit, and round euro figures chosen to be arithmetically obvious. No real
taxpayer identity, filed figure, or evidence blob appears.

The suite proves the four properties the migration claims, each against a case
that would fail if the property were absent:

* a revision carrying a pre-absorption relation-id override comes out keyed by
  the binding that inherited the join, under a RECOMPUTED content address;
* a second run over the already-migrated catalogue is a byte-level no-op,
  which is what makes the migration re-runnable after a partial failure;
* an override key the frozen join does not know is REFUSED, naming the key,
  rather than dropped -- the failure mode the migration exists to prevent;
* a revision carrying no overrides is untouched and keeps its content address,
  so the migration cannot churn revisions it has no business rewriting.

Against the encrypted store, the migration decodes only the revisions whose
stored override keys could change or be refused: none for a catalogue holding
no retired key, exactly the one that holds one otherwise, every other revision
carried over as its stored bytes. Each shape the rekey acts on is decoded and
ends as the whole-catalogue rekey ends it.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.modelos.tests.work_unit_catalogue_support import build_work_unit_catalogue

from .....core.casilla_id import CasillaId, validated_casilla_id
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.bindings import CasillaObservation
from .....domain.modelos.calculation_repository import CalculationRevisionPersistenceError
from .....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
    derive_calculation_revision_id_from_revision,
)
from .....domain.modelos.work_unit import WorkUnit
from ...storage.secure_object_namespaces import MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile, secure_object_select_log
from ..calculation_revision_override_migration import (
    OrphanedRelationOverrideError,
    migrate_stored_relation_overrides_to_binding_ids,
    rekey_calculation_revision_overrides,
)
from ..modelos_calculation import CalculationRevisionCatalogueRepository, _split_catalogue, _SplitCatalogue
from ..modelos_work_units import WorkUnitCatalogueRepository
from ..relation_binding_join import bundled_relation_binding_join, bundled_relation_binding_join_targets
from .calculation_catalogue_tamper_support import rewrite_stored_revision_catalogue
from .m303_parent_coordinate_support import parent_work_unit_id, registry_snapshot_ref, work_unit_period
from .override_migration_support import override_migration_catalogue

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

BUCKET_ID = "9a1c77e0-4b22-4c3e-9a0e-5f0b7c1d2e34"


_CASILLA_01: CasillaId = validated_casilla_id("casilla-01", surface="_CASILLA_01")

#: One retired relation id and the binding that absorbed it, read off the frozen
#: join rather than restated, so a table edit cannot leave this suite asserting
#: a correspondence the migration no longer implements.
RETIRED_RELATION_ID = "modelo-303-rel-self-compensacion-anteriores"
ABSORBING_BINDING_ID = "modelo-303-compensacion-pendiente-anteriores"
OVERRIDE_VALUE = "50.00"
_CREATED_AT = datetime(2026, 4, 2, 9, 0, 0, tzinfo=UTC)


def revision(
    *,
    relation_overrides: dict[str, str],
    amount: str = "1000.00",
    binding_overrides: dict[str, str] | None = None,
) -> CalculationRevision:
    """Build one synthetic revision whose content address matches its contents."""
    casilla_values = {_CASILLA_01: Decimal(amount)}
    revision_id = derive_calculation_revision_id(
        work_unit_id=parent_work_unit_id(BUCKET_ID),
        input_values_by_casilla_id={},
        binding_overrides=binding_overrides or {},
        casilla_values=casilla_values,
        relation_overrides=relation_overrides,
        filing_instance_evidence=None,
        source_provenance=(),
    )
    return CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=parent_work_unit_id(BUCKET_ID),
        registry_snapshot_ref=registry_snapshot_ref(),
        state=CalculationRevisionState.BORRADOR,
        filing_instance_evidence=None,
        casilla_values=casilla_values,
        observations=(
            CasillaObservation(
                casilla_id=_CASILLA_01,
                value=Decimal(amount),
                formula_id=None,
                operand_refs=(),
                operand_casilla_refs=(),
                operand_values=(),
                legal_refs=("ley-37-1992:art-78",),
                source_refs=("aeat-modelo-303-instrucciones-2026",),
            ),
        ),
        binding_overrides=binding_overrides or {},
        relation_overrides=relation_overrides,
        created_at=_CREATED_AT,
        updated_at=_CREATED_AT,
        source_provenance=(),
    )


def _parent_work_unit() -> WorkUnit:
    return WorkUnit(
        work_unit_id=parent_work_unit_id(BUCKET_ID),
        bucket_id=BUCKET_ID,
        modelo=registry_snapshot_ref().modelo,
        filing_year=registry_snapshot_ref().modelo_year,
        period=work_unit_period(),
        revision_id=registry_snapshot_ref().revision_id,
        name="303-2026-1T",
        created_at=_CREATED_AT,
        updated_at=_CREATED_AT,
    )


def seed_parent_work_unit(profile: TestRuntimeProfile) -> None:
    WorkUnitCatalogueRepository(objects=profile.repository).save(
        build_work_unit_catalogue((_parent_work_unit(),)),
    )


def test_frozen_join_carries_the_retired_relation_this_suite_migrates() -> None:
    """The fixture's relation-to-binding correspondence is the shipped table's own."""
    assert bundled_relation_binding_join()[RETIRED_RELATION_ID] == ABSORBING_BINDING_ID


def test_pre_cut_relation_override_is_rekeyed_and_the_revision_id_recomputed() -> None:
    """A stored pre-absorption override moves onto its binding under a new content address."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        stored = revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})

        result = rekey_calculation_revision_overrides(
            override_migration_catalogue(stored), operation=_authority_operation_for_test
        )

        assert result.changed
        (remap,) = result.rekeyed_revisions
        assert remap.previous_calculation_revision_id == stored.calculation_revision_id
        assert remap.calculation_revision_id != stored.calculation_revision_id
        assert remap.work_unit_id == parent_work_unit_id(BUCKET_ID)

        migrated = result.catalogue.get(remap.calculation_revision_id)
        assert migrated is not None
        assert dict(migrated.relation_overrides) == {ABSORBING_BINDING_ID: OVERRIDE_VALUE}
        # The recomputed id is the canonical derivation of the migrated contents,
        # not a value the migration invented alongside them.
        assert derive_calculation_revision_id_from_revision(migrated) == remap.calculation_revision_id

        (move,) = result.rekeyed_override_keys
        assert (move.relation_id, move.binding_id) == (RETIRED_RELATION_ID, ABSORBING_BINDING_ID)
        assert move.calculation_revision_id == stored.calculation_revision_id


def test_override_value_appears_in_no_reported_field() -> None:
    """The run's report carries identifiers only, never the taxpayer's figure."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        result = rekey_calculation_revision_overrides(
            override_migration_catalogue(revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})),
            operation=_authority_operation_for_test,
        )

        reported = result.model_dump_json(exclude={"catalogue"})

        assert OVERRIDE_VALUE not in reported


def test_second_run_over_a_migrated_catalogue_changes_nothing() -> None:
    """Idempotence: re-running rekeys nothing and moves no content address."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        first = rekey_calculation_revision_overrides(
            override_migration_catalogue(revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})),
            operation=_authority_operation_for_test,
        )

        second = rekey_calculation_revision_overrides(first.catalogue, operation=_authority_operation_for_test)

        assert not second.changed
        assert second.rekeyed_revisions == ()
        assert second.rekeyed_override_keys == ()
        assert second.unchanged_revision_ids == tuple(sorted(first.catalogue.revisions))
        assert second.catalogue == first.catalogue


def test_unknown_override_key_is_refused_rather_than_dropped() -> None:
    """An override the frozen join cannot resolve stops the run, naming the key."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        orphan = "modelo-303-rel-self-this-relation-never-existed"
        stored = revision(relation_overrides={orphan: OVERRIDE_VALUE})

        with pytest.raises(OrphanedRelationOverrideError) as refusal:
            rekey_calculation_revision_overrides(
                override_migration_catalogue(stored), operation=_authority_operation_for_test
            )

        context = refusal.value.context
        assert context is not None
        assert context["reason"] == "orphaned_relation_override"
        assert orphan in str(context["override_keys"])
        # The refusal identifies the key, never the taxpayer figure behind it.
        assert OVERRIDE_VALUE not in str(context)


def test_revision_without_overrides_is_untouched_and_keeps_its_id() -> None:
    """A revision the migration has no business rewriting keeps its content address."""
    with bundled_indexed_authority().operation() as _authority_operation_for_test:
        stored = revision(relation_overrides={})

        result = rekey_calculation_revision_overrides(
            override_migration_catalogue(stored), operation=_authority_operation_for_test
        )

        assert not result.changed
        assert result.unchanged_revision_ids == (stored.calculation_revision_id,)
        assert result.catalogue.get(stored.calculation_revision_id) is stored


def test_migration_rekeys_a_catalogue_through_encrypted_storage(tmp_path: Path) -> None:
    """End to end: the stored encrypted catalogue comes back binding-keyed."""
    with (
        bundled_indexed_authority().operation() as _authority_operation_for_test,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
        stored = revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})
        repository.save(override_migration_catalogue(stored), operation=_authority_operation_for_test)

        result = migrate_stored_relation_overrides_to_binding_ids(repository, operation=_authority_operation_for_test)

        assert result is not None
        assert result.changed
        reloaded = repository.load(operation=_authority_operation_for_test)
        assert stored.calculation_revision_id not in reloaded
        (migrated,) = tuple(reloaded.values())
        assert dict(migrated.relation_overrides) == {ABSORBING_BINDING_ID: OVERRIDE_VALUE}

        # Re-running against the now-migrated encrypted row is a no-op, so a
        # migration interrupted after its write can simply be repeated.
        rerun = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=profile.repository),
            operation=_authority_operation_for_test,
        )
        assert rerun is not None
        assert not rerun.changed
        assert tuple(repository.load(operation=_authority_operation_for_test).revisions) == tuple(reloaded.revisions)


def test_one_operation_reads_the_catalogue_for_migration_once(tmp_path: Path) -> None:
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
        repository.save(
            override_migration_catalogue(revision(relation_overrides={ABSORBING_BINDING_ID: OVERRIDE_VALUE})),
            operation=operation,
        )

        first = migrate_stored_relation_overrides_to_binding_ids(repository, operation=operation)
        second = migrate_stored_relation_overrides_to_binding_ids(repository, operation=operation)

    assert first is not None
    assert second is None


def test_the_next_operation_still_refuses_an_unknown_stored_override_key(tmp_path: Path) -> None:
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        settled = CalculationRevisionCatalogueRepository(objects=profile.repository)
        settled.save(
            override_migration_catalogue(revision(relation_overrides={ABSORBING_BINDING_ID: OVERRIDE_VALUE})),
            operation=operation,
        )
        migrate_stored_relation_overrides_to_binding_ids(settled, operation=operation)
        next_operation = CalculationRevisionCatalogueRepository(objects=profile.repository)
        next_operation.save(
            override_migration_catalogue(revision(relation_overrides={"not-a-known-key": OVERRIDE_VALUE})),
            operation=operation,
        )

        for _attempt in range(2):
            # A refused run settles nothing, so the operation's next caller is refused too.
            with pytest.raises(OrphanedRelationOverrideError):
                migrate_stored_relation_overrides_to_binding_ids(next_operation, operation=operation)


def _stored_catalogue_payload_selects(selects: list[str]) -> list[str]:
    """Keep only the reads that fetch the encrypted payload column, not its stored digest."""
    return [statement for statement in selects if re.search(r"\bpayload\b", statement.lower().split(" from ", 1)[0])]


def test_a_new_repository_reads_no_payload_for_a_catalogue_published_without_overrides(tmp_path: Path) -> None:
    """Each calculation composes a new repository; the bytes it published need no second read."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        publisher = CalculationRevisionCatalogueRepository(objects=profile.repository)
        publisher.save_with_secure_object_writes(
            override_migration_catalogue(revision(relation_overrides={})), (), operation=operation
        )

        next_calculation = CalculationRevisionCatalogueRepository(objects=profile.repository)
        with secure_object_select_log(profile.repository.engine) as selects:
            result = migrate_stored_relation_overrides_to_binding_ids(next_calculation, operation=operation)

    assert result is None
    assert _stored_catalogue_payload_selects(selects) == []


def _catalogue_bytes_written_by_another_process(tmp_path: Path) -> bytes:
    """An override-free catalogue in bytes this process never wrote.

    The same envelope with different JSON spacing stands in for another
    process's writer: the meaning is equal while the exact bytes are new here.
    """
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path / "writer", bucket_id=BUCKET_ID) as writer,
    ):
        seed_parent_work_unit(writer)
        CalculationRevisionCatalogueRepository(objects=writer.repository).save(
            override_migration_catalogue(revision(relation_overrides={})), operation=operation
        )
        record = writer.repository.load(
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            expected_class=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity,
            max_supported_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
        )
    assert record is not None
    return json.dumps(json.loads(record.payload), indent=1).encode()


def test_a_catalogue_learned_override_free_by_a_read_needs_no_second_read(tmp_path: Path) -> None:
    """A row this process did not write is read once, then its exact bytes are known."""
    payload = _catalogue_bytes_written_by_another_process(tmp_path)
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path / "reader", bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        profile.repository.save(
            namespace=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
            object_key=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
            classification=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity,
            schema_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
            written_at=datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC),
            payload=payload,
        )

        first = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
        )
        second = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
        )

    assert first is not None
    assert not first.changed
    assert second is None


def test_a_retired_key_landing_after_an_override_free_proof_is_still_migrated(tmp_path: Path) -> None:
    """Another writer moving the row off the proven bytes makes the next run do the work."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        proven = CalculationRevisionCatalogueRepository(objects=profile.repository)
        proven.save_with_secure_object_writes(
            override_migration_catalogue(revision(relation_overrides={})), (), operation=operation
        )
        assert migrate_stored_relation_overrides_to_binding_ids(proven, operation=operation) is None

        CalculationRevisionCatalogueRepository(objects=profile.repository).save(
            override_migration_catalogue(revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})),
            operation=operation,
        )

        next_calculation = CalculationRevisionCatalogueRepository(objects=profile.repository)
        result = migrate_stored_relation_overrides_to_binding_ids(next_calculation, operation=operation)
        reloaded = next_calculation.load(operation=operation)

    assert result is not None
    assert result.changed
    (migrated,) = tuple(reloaded.values())
    assert dict(migrated.relation_overrides) == {ABSORBING_BINDING_ID: OVERRIDE_VALUE}


def test_a_published_catalogue_holding_a_retired_key_earns_no_proof(tmp_path: Path) -> None:
    """Bytes holding any override are never remembered, so publishing one cannot skip its migration."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        CalculationRevisionCatalogueRepository(objects=profile.repository).save_with_secure_object_writes(
            override_migration_catalogue(revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})),
            (),
            operation=operation,
        )

        repository = CalculationRevisionCatalogueRepository(objects=profile.repository)
        assert not repository.stored_catalogue_is_known_override_free()
        result = migrate_stored_relation_overrides_to_binding_ids(repository, operation=operation)

    assert result is not None
    assert result.changed


def test_a_proof_for_one_store_does_not_skip_another_store_of_the_same_bucket(tmp_path: Path) -> None:
    """A second store carrying the same bucket id is judged by its own row's bytes."""
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path / "proven", bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        CalculationRevisionCatalogueRepository(objects=profile.repository).save_with_secure_object_writes(
            override_migration_catalogue(revision(relation_overrides={})), (), operation=operation
        )
        assert CalculationRevisionCatalogueRepository(
            objects=profile.repository
        ).stored_catalogue_is_known_override_free()
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path / "other", bucket_id=BUCKET_ID) as other,
    ):
        seed_parent_work_unit(other)
        CalculationRevisionCatalogueRepository(objects=other.repository).save(
            override_migration_catalogue(revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE})),
            operation=operation,
        )

        result = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=other.repository), operation=operation
        )

    assert result is not None
    assert result.changed


@pytest.fixture
def decoded(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counter[str]]:
    """Count each stored revision the repository decodes, decoding it with the real validator."""
    seen: Counter[str] = Counter()
    validate = CalculationRevisionCatalogueRepository._validated_catalogue

    def validating(self: CalculationRevisionCatalogueRepository, payload: bytes, **arguments: Any) -> Any:
        seen.update(json.loads(payload)["payload"]["revisions"].keys())
        return validate(self, payload, **arguments)

    monkeypatch.setattr(CalculationRevisionCatalogueRepository, "_validated_catalogue", validating)
    yield seen


def _stored_row(profile: TestRuntimeProfile) -> tuple[str, _SplitCatalogue]:
    """The catalogue row's storage revision and its payload split into revisions."""
    record = profile.repository.load(
        MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.namespace,
        MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.require_default_object_key(),
        expected_class=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.sensitivity,
        max_supported_version=MODELO_CALCULATION_REVISION_CATALOGUE_NAMESPACE.schema_version,
    )
    assert record is not None
    split = _split_catalogue(record.payload)
    assert split is not None
    return record.revision_id, split


def _store_as_another_process_wrote_it(profile: TestRuntimeProfile, catalogue: CalculationRevisionCatalogue) -> None:
    """Save ``catalogue``, then rewrite its row in bytes this process never wrote, meaning kept."""
    with bundled_indexed_authority().operation() as operation:
        CalculationRevisionCatalogueRepository(objects=profile.repository).save(catalogue, operation=operation)
    rewrite_stored_revision_catalogue(profile.repository, lambda _envelope: None)


def _plain_revisions(count: int) -> list[CalculationRevision]:
    return [revision(relation_overrides={}, amount=f"{index + 1}00.00") for index in range(count)]


def _dumps(catalogue: CalculationRevisionCatalogue) -> dict[str, Any]:
    context = {"secure_calculation_revision": True}
    return {key: item.model_dump(mode="json", context=context) for key, item in catalogue.revisions.items()}


def _other_join_target() -> str:
    return sorted(bundled_relation_binding_join_targets() - {ABSORBING_BINDING_ID})[0]


def test_a_catalogue_holding_no_retired_key_decodes_no_revision_and_writes_nothing(
    tmp_path: Path, decoded: Counter[str]
) -> None:
    """Neither a revision without overrides nor one keyed by join targets alone can change, so none is decoded."""
    stored = CalculationRevisionCatalogue(
        revisions={
            item.calculation_revision_id: item
            for item in (
                *_plain_revisions(5),
                revision(relation_overrides={ABSORBING_BINDING_ID: OVERRIDE_VALUE}, amount="900.00"),
            )
        }
    )
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        _store_as_another_process_wrote_it(profile, stored)
        revision_before, before = _stored_row(profile)
        decoded.clear()

        result = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
        )
        decoded_by_the_migration = Counter(decoded)
        revision_after, after = _stored_row(profile)

    assert result is not None
    assert not result.changed
    assert result.unchanged_revision_ids == tuple(sorted(stored.revisions))
    assert decoded_by_the_migration == Counter()
    assert revision_after == revision_before
    assert after.text == before.text


def test_only_the_revision_holding_a_retired_key_is_decoded_and_rekeyed_as_before(
    tmp_path: Path, decoded: Counter[str]
) -> None:
    """One legacy revision among many: it alone is decoded, it ends as the whole rekey ends it, the rest keep their bytes."""
    legacy = revision(relation_overrides={RETIRED_RELATION_ID: OVERRIDE_VALUE}, amount="777.00")
    stored = CalculationRevisionCatalogue(
        revisions={
            item.calculation_revision_id: item
            for item in (
                *_plain_revisions(5),
                legacy,
                revision(relation_overrides={_other_join_target(): "70.00"}, amount="900.00"),
            )
        }
    )
    with bundled_indexed_authority().operation() as operation:
        expected = rekey_calculation_revision_overrides(stored, operation=operation)
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        _store_as_another_process_wrote_it(profile, stored)
        _revision_before, before = _stored_row(profile)
        decoded.clear()

        result = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
        )
        decoded_by_the_migration = Counter(decoded)
        _revision_after, after = _stored_row(profile)
        reloaded = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)

    assert decoded_by_the_migration == Counter({legacy.calculation_revision_id: 1})
    assert result is not None
    assert result.rekeyed_revisions == expected.rekeyed_revisions
    assert result.rekeyed_override_keys == expected.rekeyed_override_keys
    assert result.unchanged_revision_ids == expected.unchanged_revision_ids
    assert _dumps(reloaded) == _dumps(expected.catalogue)
    (remap,) = expected.rekeyed_revisions
    assert set(after.keys) == set(before.keys) - {remap.previous_calculation_revision_id} | {
        remap.calculation_revision_id
    }
    for key in expected.unchanged_revision_ids:
        assert after.revision_json(key) == before.revision_json(key)


def _two_retired_relations_onto_one_binding() -> tuple[str, str]:
    by_binding: defaultdict[str, list[str]] = defaultdict(list)
    for relation_id, binding_id in bundled_relation_binding_join().items():
        by_binding[binding_id].append(relation_id)
    first, second = next(sorted(relations)[:2] for relations in by_binding.values() if len(relations) > 1)
    return first, second


def _binding_declared_after_the_cut(operation: PinnedAuthorityOperation) -> str:
    ref = registry_snapshot_ref()
    snapshot = operation.snapshot(
        ref.modelo, filing_year=ref.modelo_year, period=ref.period, revision_id=ref.revision_id
    )
    declared = {binding.id for binding in snapshot.revision.bindings}
    join = bundled_relation_binding_join()
    return sorted(declared - bundled_relation_binding_join_targets() - set(join))[0]


_SHAPES: dict[str, Callable[[PinnedAuthorityOperation], dict[str, str]]] = {
    "retired_relation": lambda _operation: {RETIRED_RELATION_ID: OVERRIDE_VALUE},
    "retired_relations_folding_alike": lambda _operation: dict.fromkeys(
        _two_retired_relations_onto_one_binding(), OVERRIDE_VALUE
    ),
    "retired_relations_folding_apart": lambda _operation: dict(
        zip(_two_retired_relations_onto_one_binding(), (OVERRIDE_VALUE, "60.00"), strict=True)
    ),
    "retired_relation_beside_a_binding": lambda _operation: {
        RETIRED_RELATION_ID: OVERRIDE_VALUE,
        _other_join_target(): "70.00",
    },
    "unknown_key": lambda _operation: {"not-a-known-key": OVERRIDE_VALUE},
    "binding_declared_after_the_cut": lambda operation: {_binding_declared_after_the_cut(operation): OVERRIDE_VALUE},
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_every_shape_the_rekey_acts_on_is_decoded_and_ends_as_the_whole_rekey_ends_it(
    tmp_path: Path, decoded: Counter[str], shape: str
) -> None:
    with bundled_indexed_authority().operation() as operation:
        planted = revision(relation_overrides=_SHAPES[shape](operation), amount="777.00")
        stored = CalculationRevisionCatalogue(
            revisions={item.calculation_revision_id: item for item in (*_plain_revisions(2), planted)}
        )
        expected: object
        try:
            expected = rekey_calculation_revision_overrides(stored, operation=operation)
        except CalculationRevisionPersistenceError as refusal:
            expected = (type(refusal), refusal.context)
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        _store_as_another_process_wrote_it(profile, stored)
        decoded.clear()
        outcome: object
        try:
            result = migrate_stored_relation_overrides_to_binding_ids(
                CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
            )
        except CalculationRevisionPersistenceError as refusal:
            decoded_by_the_migration = Counter(decoded)
            outcome = (type(refusal), refusal.context)
        else:
            decoded_by_the_migration = Counter(decoded)
            assert result is not None
            reloaded = CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation)
            outcome = result.model_copy(update={"catalogue": CalculationRevisionCatalogue()})
            assert not isinstance(expected, tuple)
            assert _dumps(reloaded) == _dumps(expected.catalogue)
            expected = expected.model_copy(update={"catalogue": CalculationRevisionCatalogue()})

    assert decoded_by_the_migration == Counter({planted.calculation_revision_id: 1})
    assert outcome == expected


def test_an_override_member_that_is_not_an_object_is_decoded_and_refused_as_a_whole_read_refuses(
    tmp_path: Path,
) -> None:
    stored = CalculationRevisionCatalogue(
        revisions={item.calculation_revision_id: item for item in _plain_revisions(3)}
    )
    broken = sorted(stored.revisions)[0]

    def overrides_as_null(envelope: dict[str, Any]) -> None:
        envelope["payload"]["revisions"][broken]["relation_overrides"] = None

    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        _store_as_another_process_wrote_it(profile, stored)
        rewrite_stored_revision_catalogue(profile.repository, overrides_as_null)
        with pytest.raises(CalculationRevisionPersistenceError) as whole_read:
            tuple(CalculationRevisionCatalogueRepository(objects=profile.repository).load(operation=operation).values())
        with pytest.raises(CalculationRevisionPersistenceError) as migration:
            migrate_stored_relation_overrides_to_binding_ids(
                CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
            )

    assert migration.value.context == whole_read.value.context
    assert migration.value.context is not None
    assert migration.value.context["calculation_revision_id"] == broken


def test_a_retired_key_written_only_inside_a_string_value_changes_nothing(tmp_path: Path) -> None:
    """Text that reads like a retired override inside a stored string is no override: nothing is rewritten."""
    lookalike = json.dumps({"relation_overrides": {RETIRED_RELATION_ID: OVERRIDE_VALUE}})
    holder = revision(relation_overrides={}, amount="777.00", binding_overrides={_other_join_target(): lookalike})
    stored = CalculationRevisionCatalogue(
        revisions={item.calculation_revision_id: item for item in (*_plain_revisions(2), holder)}
    )
    with (
        bundled_indexed_authority().operation() as operation,
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile,
    ):
        seed_parent_work_unit(profile)
        _store_as_another_process_wrote_it(profile, stored)
        revision_before, before = _stored_row(profile)
        assert RETIRED_RELATION_ID in before.revision_json(holder.calculation_revision_id)

        result = migrate_stored_relation_overrides_to_binding_ids(
            CalculationRevisionCatalogueRepository(objects=profile.repository), operation=operation
        )
        revision_after, after = _stored_row(profile)

    assert result is not None
    assert not result.changed
    assert revision_after == revision_before
    assert after.text == before.text
