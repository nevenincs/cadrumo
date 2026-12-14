"""Real-binary tests for the reviewed DP30302 semantic field matrix."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TypedDict

import pytest
from pydantic import ValidationError

from cadrumo.core.filing_projection_ref import (
    M303RegimenSimplificadoFact,
    M303RegimenSimplificadoFactProjectionRef,
    compile_filing_projection_ref,
)
from cadrumo.domain.calculations.registry.errors import RegistryValidationError

from ...compiler.authority import compiled_bundled_authority
from ...pipeline.record_design_intermediate import RecordDesignIntermediateField
from ..dp30302_field_matrix import (
    DP30302EpochFieldMatrix,
    DP30302FieldPartition,
    DP30302RepeatingModuleFamily,
    DP30302RepeatingModuleFamilyEpoch,
    classify_dp30302_field_description,
    dp30302_activity_slot,
    dp30302_epoch_coordinates,
    dp30302_epochs,
    generalize_dp30302_field_description,
    load_dp30302_epoch_intermediates,
    load_dp30302_field_matrix,
    measure_dp30302_epoch,
    measure_dp30302_field_matrix,
    resolve_dp30302_module_sub_indices,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

#: The matrix is kept beside the analysis module; anchor the test path to that
#: owner package rather than to the test runner's current working directory.
_ARTEFACT_PATH = Path(__file__).resolve().parent.parent / "dp30302_field_matrix.toml"


#: Floors for the corpus the two exhaustiveness gates below iterate. Every
#: assertion in both runs INSIDE the loop over this mapping, so a shrunken
#: load leaves them reporting green having judged nothing. The first gate is
#: even named for the coverage it assumes -- 'across all five epochs' -- a
#: claim the code never checked. Live: five epochs carrying 153, 153, 163,
#: 166 and 166 fields. Both floors are needed: an epoch present but EMPTY
#: satisfies a count of epochs while contributing no field to judge.
_MINIMUM_DP30302_EPOCHS = 5
_MINIMUM_DP30302_FIELDS_PER_EPOCH = 100


def _first_epoch() -> str:
    return dp30302_epochs()[0]


def _first_source_ref() -> str:
    return dp30302_epoch_coordinates()[0].source_ref


@cache
def _epoch_revision_ids() -> tuple[str, ...]:
    """Return the M303 revision each design epoch is filed under, in epoch order."""
    authority = compiled_bundled_authority()
    return tuple(
        authority.inspect_revision("303", filing_year=coordinate.filing_year, period=coordinate.period).revision_id
        for coordinate in dp30302_epoch_coordinates()
    )


def _dp30302_sheets() -> dict[str, tuple[RecordDesignIntermediateField, ...]]:
    """Load every epoch's real DP30302 field set through validated snapshots."""
    out: dict[str, tuple[RecordDesignIntermediateField, ...]] = {}
    for intermediate in load_dp30302_epoch_intermediates(compiled_bundled_authority()):
        sheet = next(sheet for sheet in intermediate.sheets if sheet.record_identity == "DP30302")
        out[intermediate.source.design_epoch] = sheet.fields
    assert len(out) >= _MINIMUM_DP30302_EPOCHS, (
        f"only {len(out)} DP30302 epoch(s) loaded ({sorted(out)}); the gates that iterate "
        "this mapping assert nothing over the epochs it stopped reaching"
    )
    for epoch, fields in sorted(out.items()):
        assert len(fields) >= _MINIMUM_DP30302_FIELDS_PER_EPOCH, (
            f"epoch {epoch} carries only {len(fields)} DP30302 field(s); an epoch present "
            "but empty passes an epoch count while giving both gates nothing to classify"
        )
    return out


# --- classification exhaustiveness (structural property, not a tally) ------


def test_every_real_dp30302_field_across_all_five_epochs_classifies_without_refusal() -> None:
    """The six reviewed partitions must be exhaustive over every real anchor."""
    for epoch, fields in _dp30302_sheets().items():
        partitions = [classify_dp30302_field_description(field.normalized_description) for field in fields]
        assert len(partitions) == len(fields), epoch
        # Disjointness and exhaustiveness are structural: classify returns exactly
        # one enum member per field or raises, so summing per-partition counts
        # always reconstructs the total by construction. The real assertion is
        # that no field required the fail-closed branch below.
        assert all(isinstance(partition, DP30302FieldPartition) for partition in partitions)


def test_classify_refuses_a_description_outside_the_six_reviewed_shapes() -> None:
    """A description matching none of the reviewed shapes must fail closed."""
    with pytest.raises(RegistryValidationError, match="does not resolve to a reviewed partition"):
        classify_dp30302_field_description("Something AEAT never actually printed")


def test_classify_distinguishes_numbered_boxes_from_per_activity_letter_operands() -> None:
    """A trailing single-letter operand must never be mistaken for an official box."""
    assert (
        classify_dp30302_field_description(
            "Liquidación (3) - RS - (B) Actividades en RS (exc. a, g y f) - Actividad 1 - Cuota mínima [L]",
        )
        is DP30302FieldPartition.NO_AGRICOLA
    )
    assert (
        classify_dp30302_field_description(
            "Liquidación (3) - RS - Resultado RS ( [54] - [57] ) [58]",
        )
        is DP30302FieldPartition.NUMBERED
    )


# --- sub-index resolution (structural property) -----------------------------


def test_module_sub_indices_are_contiguous_and_gapless_against_real_fields() -> None:
    """Every repeating module family must resolve to a dense 1..N sub-index run."""
    for epoch, fields in _dp30302_sheets().items():
        sub_indices = resolve_dp30302_module_sub_indices(fields)
        groups: dict[tuple[int, str], list[int]] = {}
        for field in fields:
            slot = dp30302_activity_slot(field.normalized_description)
            if slot is None:
                continue
            key = (slot, generalize_dp30302_field_description(field.normalized_description))
            groups.setdefault(key, []).append(sub_indices[field.ordinal])
        for key, indices in groups.items():
            assert sorted(indices) == list(range(1, len(indices) + 1)), (epoch, key, indices)


def test_resolve_module_sub_indices_refuses_a_duplicate_ordinal_within_one_group() -> None:
    """A corrupted or re-partitioned anchor sharing an ordinal must refuse, not guess an order."""
    fields = _dp30302_sheets()[_first_epoch()]
    mesas_capacidad = [
        field
        for field in fields
        if generalize_dp30302_field_description(field.normalized_description).endswith("Módulo Mesas - Capacidad")
        and dp30302_activity_slot(field.normalized_description) == 1
    ]
    assert len(mesas_capacidad) >= 2
    corrupted = mesas_capacidad[0].model_copy(update={"ordinal": mesas_capacidad[1].ordinal})
    perturbed = (corrupted, mesas_capacidad[1], *mesas_capacidad[2:])

    with pytest.raises(RegistryValidationError, match="duplicate ordinals"):
        resolve_dp30302_module_sub_indices(perturbed)


# --- persisted artefact freshness (anti-drift roundtrip) --------------------


def test_persisted_matrix_matches_a_fresh_measurement_of_the_five_binaries() -> None:
    """The checked-in artefact must still describe the live hash-pinned binaries."""
    persisted = load_dp30302_field_matrix(_ARTEFACT_PATH)
    live = measure_dp30302_field_matrix(compiled_bundled_authority())
    assert persisted == live


def test_every_epoch_measurement_uses_its_selected_validated_registry_inspection() -> None:
    """The parser may read only the source the selected M303 revision admits."""
    authority = compiled_bundled_authority()
    intermediates = load_dp30302_epoch_intermediates(authority)
    coordinates = dp30302_epoch_coordinates()
    assert len(intermediates) == len(coordinates)
    for coordinate, intermediate in zip(coordinates, intermediates, strict=True):
        inspection = authority.inspect_revision("303", filing_year=coordinate.filing_year, period=coordinate.period)
        assert intermediate.source.source_ref == coordinate.source_ref
        assert intermediate.source.source_ref in inspection.revision_source_refs
        assert inspection.sources[coordinate.source_ref].sha256 == intermediate.source.source_sha256


def test_persisted_matrix_reflects_the_two_corrected_constants() -> None:
    """The artefact must retain the two corrections, not the earlier deficit-audit constants."""
    persisted = load_dp30302_field_matrix(_ARTEFACT_PATH)
    by_epoch = {epoch.epoch: epoch for epoch in persisted.epochs}
    epochs = dp30302_epochs()
    assert tuple(by_epoch[epoch].no_agricola for epoch in epochs) == (114, 110, 116, 122, 122)
    assert tuple(by_epoch[epoch].agricola for epoch in epochs) == (20, 20, 24, 20, 20)
    assert tuple(by_epoch[epoch].simplified for epoch in epochs) == (134, 130, 140, 142, 142)


class _ProjectionEndpoint(TypedDict):
    """One persisted projection-endpoint entry, as ``rtoml`` returns it."""

    projection_ref: dict[str, object]


def _projection_kind(endpoint: _ProjectionEndpoint) -> str:
    """Return the endpoint's discriminant, typed as the ``str`` it is persisted as."""
    kind = endpoint["projection_ref"].get("projection_kind", "")
    assert isinstance(kind, str), f"projection_kind must be a string, found {kind!r}"
    return kind


def _projection_endpoints(revision_id: str) -> tuple[_ProjectionEndpoint, ...]:
    """Return every projection endpoint a revision resolves to, as persisted-shape mappings.

    Read through the compiled authority rather than the fragment files: an
    edition may store only its changes against a baseline, so the files on disk
    are not the declaration a filing uses.
    """
    revision = compiled_bundled_authority().modelo("303").revisions[revision_id]
    return tuple(
        _ProjectionEndpoint(projection_ref=endpoint.model_dump(mode="json")["projection_ref"])
        for endpoint in revision.projection_endpoints
    )


def test_real_dp30302_anchors_keep_other_countries_refund_distinct_from_quarterly_quotas() -> None:
    """The two adjacent 4T concepts are distinct typed declarations, never a shared fact."""
    fields = _dp30302_sheets()[_first_epoch()]
    descriptions = tuple(field.normalized_description for field in fields)
    assert any("Devolución cuotas soportadas otros países" in item for item in descriptions)
    assert any("Cuotas soportadas - 4T" in item for item in descriptions)

    refs = tuple(
        compile_filing_projection_ref(item["projection_ref"])
        for item in _projection_endpoints(_epoch_revision_ids()[0])
    )
    non_agricultural_slot_one = {
        ref.fact
        for ref in refs
        if isinstance(ref, M303RegimenSimplificadoFactProjectionRef)
        and ref.cohort.value == "no_agricola"
        and ref.slot == 1
    }
    assert M303RegimenSimplificadoFact.DEVOLUCION_CUOTAS_SOPORTADAS_OTROS_PAISES in non_agricultural_slot_one
    assert M303RegimenSimplificadoFact.CUOTAS_SOPORTADAS_CUARTO_TRIMESTRE in non_agricultural_slot_one


def test_real_dp30302_declarations_keep_the_reviewed_epoch_multiplicity() -> None:
    """The hash-pinned designs, rather than a generated count, govern every repeated fact."""
    # One entry per design epoch, in the order of DP30302_EPOCHS.
    expected = dict(
        zip(
            _epoch_revision_ids(),
            (
                (208, 134, {"superficie_horno_dias_cuarto_trimestre": {None}}),
                (204, 130, {"superficie_horno_dias_cuarto_trimestre": {None}}),
                (214, 140, {"superficie_horno_dias_cuarto_trimestre": {None}}),
                (
                    216,
                    142,
                    {
                        "superficie_horno_dias_cuarto_trimestre": {1, 2, 3, 4},
                        "superficie_horno_cuarto_trimestre": {1, 2, 3, 4},
                    },
                ),
                (
                    216,
                    142,
                    {
                        "superficie_horno_dias_cuarto_trimestre": {1, 2, 3, 4},
                        "superficie_horno_cuarto_trimestre": {1, 2, 3, 4},
                    },
                ),
            ),
            strict=True,
        )
    )
    always_repeated = {
        "mesas_capacidad",
        "mesas_dias_cuarto_trimestre",
        "mesas_numero",
    }

    for revision_id, (total, simplified, epoch_specific) in expected.items():
        endpoints = _projection_endpoints(revision_id)
        simplified_endpoints = tuple(
            item for item in endpoints if _projection_kind(item).startswith("m303_regimen_simplificado_")
        )
        simplified_refs = tuple(
            compiled
            for item in simplified_endpoints
            if _projection_kind(item) == "m303_regimen_simplificado_fact"
            for compiled in (compile_filing_projection_ref(item["projection_ref"]),)
            if isinstance(compiled, M303RegimenSimplificadoFactProjectionRef)
        )
        assert len(endpoints) == total
        assert len(simplified_endpoints) == simplified
        for fact in always_repeated:
            assert {
                ref.sub_index
                for ref in simplified_refs
                if ref.fact.value == fact and ref.cohort.value == "no_agricola" and ref.slot == 1
            } == {1, 2, 3, 4}
        for fact, sub_indices in epoch_specific.items():
            assert {
                ref.sub_index
                for ref in simplified_refs
                if ref.fact.value == fact and ref.cohort.value == "no_agricola" and ref.slot == 1
            } == sub_indices


def test_persisted_matrix_carries_a_family_whose_cardinality_transitions_across_epochs() -> None:
    """At least one repeating family must genuinely vary rather than being a flat constant."""
    persisted = load_dp30302_field_matrix(_ARTEFACT_PATH)
    cardinalities_by_family = [
        {entry.epoch: entry.sub_index_cardinality for entry in family.epochs}
        for family in persisted.repeating_module_families
    ]
    assert any(len(set(cardinalities.values())) > 1 for cardinalities in cardinalities_by_family)


def test_a_repartitioned_real_anchor_desynchronises_the_persisted_matrix() -> None:
    """A changed real input anchor must produce an observable persisted-matrix mismatch."""
    persisted = load_dp30302_field_matrix(_ARTEFACT_PATH)
    intermediate = next(
        item
        for item in load_dp30302_epoch_intermediates(compiled_bundled_authority())
        if item.source.design_epoch == _first_epoch()
    )
    sheet = next(item for item in intermediate.sheets if item.record_identity == "DP30302")
    anchor = next(
        field
        for field in sheet.fields
        if field.normalized_description
        == "Liquidación (3) - RS - (B) Actividades en RS (exc. a, g y f) - Actividad 1 - Epigrafe IAE"
    )
    repartitioned_anchor = anchor.model_copy(update={"normalized_description": "Reservado para la AEAT"})
    repartitioned_sheet = sheet.model_copy(
        update={
            "fields": tuple(
                repartitioned_anchor if field.ordinal == anchor.ordinal else field for field in sheet.fields
            ),
        },
    )
    repartitioned_intermediate = intermediate.model_copy(
        update={
            "sheets": tuple(
                repartitioned_sheet if item.record_identity == "DP30302" else item for item in intermediate.sheets
            ),
        },
    )
    first_epoch = _first_epoch()
    reclassified_epoch, _, _ = measure_dp30302_epoch(
        repartitioned_intermediate,
        epoch=first_epoch,
    )
    persisted_epoch = next(epoch for epoch in persisted.epochs if epoch.epoch == first_epoch)
    assert reclassified_epoch.no_agricola == persisted_epoch.no_agricola - 1
    assert reclassified_epoch.reserve == persisted_epoch.reserve + 1


# --- schema invariants (bite-provable structurally, no real binary needed) --


def test_epoch_matrix_refuses_a_partition_sum_that_does_not_equal_the_total() -> None:
    with pytest.raises(ValidationError, match="expected total"):
        DP30302EpochFieldMatrix(
            epoch=_first_epoch(),
            source_ref=_first_source_ref(),
            source_sha256="0" * 64,
            total=153,
            agricola=20,
            no_agricola=114,
            simplified=134,
            numbered=12,
            constant=5,
            reserve=1,
            producer=0,  # deliberately wrong: sums to 152, not 153
        )


def test_epoch_matrix_refuses_a_simplified_count_that_is_not_its_two_cohort_total() -> None:
    with pytest.raises(ValidationError, match="must equal agrícola plus no agrícola"):
        DP30302EpochFieldMatrix(
            epoch=_first_epoch(),
            source_ref=_first_source_ref(),
            source_sha256="0" * 64,
            total=153,
            agricola=20,
            no_agricola=114,
            simplified=133,
            numbered=12,
            constant=5,
            reserve=1,
            producer=1,
        )


def test_repeating_family_refuses_a_cardinality_that_never_exceeds_one() -> None:
    with pytest.raises(ValidationError, match="never exceeds one occurrence per slot"):
        DP30302RepeatingModuleFamily(
            generalized_description="not actually repeating",
            epochs=(DP30302RepeatingModuleFamilyEpoch(epoch=_first_epoch(), sub_index_cardinality=1),),
        )


def test_repeating_family_refuses_an_unknown_epoch_name() -> None:
    with pytest.raises(ValidationError, match="unknown epoch"):
        DP30302RepeatingModuleFamily(
            generalized_description="a family",
            epochs=(
                DP30302RepeatingModuleFamilyEpoch(epoch="no-such-epoch", sub_index_cardinality=4),
                DP30302RepeatingModuleFamilyEpoch(epoch=_first_epoch(), sub_index_cardinality=1),
            ),
        )


def test_load_dp30302_field_matrix_refuses_a_missing_path(tmp_path: Path) -> None:
    with pytest.raises(RegistryValidationError, match="must be a real file"):
        load_dp30302_field_matrix(tmp_path / "does-not-exist.toml")
