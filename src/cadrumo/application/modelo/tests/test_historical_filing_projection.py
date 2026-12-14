"""Historical content uses the selected saved revision even after observations change."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....core.casilla_id import validated_casilla_id
from ....domain.calculations.registry.bindings import CasillaObservation
from ....domain.calculations.registry.formula_runtime import RegistryCalculationUnresolvedOutcome
from ....domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
    CalculationRevisionState,
    derive_calculation_revision_id,
    derive_calculation_revision_id_from_revision,
)
from ....domain.modelos.calculation_revision_sources import CalculationSourceIssue
from ....domain.modelos.filing_record import derive_filing_record_id
from ....domain.modelos.row_models import Modelo184MemberRow
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..filing_record_view_operation import ModeloFilingRecordViewRequest, capture
from ..historical_filing_projection import (
    ModeloHistoricalContextEntryProjection,
    ModeloHistoricalFilingContentProjection,
    ModeloHistoricalUnresolvedProjection,
    compare_historical_filing_content,
    project_historical_filing_content,
)
from .test_filing_record_view_operation import PROFILE, Repository, filing_record_view_operation_bundle, source

_FILING_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def _revision() -> CalculationRevision:
    unit, _record = source()
    casilla_id = validated_casilla_id("01", surface="saved filing test")
    outputs = {casilla_id: Decimal("7.125")}
    issues = (
        CalculationSourceIssue(
            reason="unresolved_binding",
            binding_source=None,
            message="Saved missing source",
            casilla_id=casilla_id,
        ),
    )
    revision_id = derive_calculation_revision_id(
        work_unit_id=unit.work_unit_id,
        input_values_by_casilla_id={},
        binding_overrides={},
        casilla_values=outputs,
        source_provenance=(),
        source_issues=issues,
        filing_instance_evidence=None,
    )
    now = datetime(1980, 4, 10, 9, tzinfo=UTC)
    return CalculationRevision(
        calculation_revision_id=revision_id,
        work_unit_id=unit.work_unit_id,
        registry_snapshot_ref=RegistrySnapshotRef(
            modelo="303", modelo_year=_FILING_YEAR, period="1T", revision_id=f"saved-{_FILING_YEAR}"
        ),
        state=CalculationRevisionState.BORRADOR,
        casilla_values=outputs,
        observations=(
            CasillaObservation(
                casilla_id=casilla_id,
                value=Decimal("7.125"),
                legal_refs=("saved-law",),
                source_refs=("saved-publication",),
            ),
        ),
        source_provenance=(),
        source_issues=issues,
        filing_instance_evidence=None,
        created_at=now,
        updated_at=now,
    )


def test_real_filing_view_selects_historical_content_and_keeps_current_layers_separate(
    operation: PinnedAuthorityOperation,
) -> None:
    revision = _revision()
    unit, source_record = source()
    record = source_record.model_copy(
        update={
            "calculation_revision_id": revision.calculation_revision_id,
            "filing_record_id": derive_filing_record_id(
                work_unit_id=revision.work_unit_id,
                calculation_revision_id=revision.calculation_revision_id,
                filed_by=source_record.filed_by,
            ),
        }
    )
    bundle = filing_record_view_operation_bundle(record=record, unit=unit)
    object.__setattr__(
        bundle,
        "calculation",
        Repository(
            str(PROFILE),
            CalculationRevisionCatalogue(
                revisions={revision.calculation_revision_id: revision},
            ),
        ),
    )
    result = capture(
        ModeloFilingRecordViewRequest(profile_id=PROFILE, filing_record_id=record.filing_record_id),
        bundle,
        operation=operation,
    )
    historical = result.historical_content
    assert historical.availability == "available"
    assert historical.observations[0].value == "7.125"
    assert historical.observations[0].legal_refs == ("saved-law",)
    assert historical.source_issues == revision.source_issues
    assert historical.registry_snapshot_ref is not None
    assert historical.registry_snapshot_ref.revision_id == revision.registry_snapshot_ref.revision_id
    assert result.observation_layers.official is not None
    assert result.observation_layers.official.casilla_values == (("01", "10.25"),)
    assert ModeloHistoricalFilingContentProjection.model_validate_json(historical.model_dump_json()) == historical


def test_missing_saved_revision_cannot_substitute_current_values(operation: PinnedAuthorityOperation) -> None:
    _unit, record = source()
    result = capture(
        ModeloFilingRecordViewRequest(profile_id=PROFILE, filing_record_id=record.filing_record_id),
        filing_record_view_operation_bundle(),
        operation=operation,
    )
    assert result.historical_content.availability == "missing"
    assert result.historical_content.observations == ()
    with pytest.raises(ValidationError):
        ModeloHistoricalFilingContentProjection(
            calculation_revision_id=record.calculation_revision_id,
            availability="missing",
            state=CalculationRevisionState.BORRADOR,
        )


@pytest.mark.parametrize("defect", ["revision", "coordinate", "values", "observation"])
def test_historical_content_refuses_substitution_and_corrupt_saved_content(defect: str) -> None:
    revision = _revision()
    _unit, source_record = source()
    record = source_record.model_copy(
        update={
            "calculation_revision_id": revision.calculation_revision_id,
            "filing_record_id": derive_filing_record_id(
                work_unit_id=revision.work_unit_id,
                calculation_revision_id=revision.calculation_revision_id,
                filed_by=source_record.filed_by,
            ),
        }
    )
    if defect == "revision":
        changed = revision.model_copy(update={"calculation_revision_id": "b" * 64})
    elif defect == "coordinate":
        changed = revision.model_copy(
            update={"registry_snapshot_ref": revision.registry_snapshot_ref.model_copy(update={"period": "2T"})}
        )
    elif defect == "values":
        changed = revision.model_copy(
            update={"casilla_values": {validated_casilla_id("01", surface="test"): Decimal("999")}}
        )
    else:
        changed = revision.model_copy(
            update={"observations": (revision.observations[0].model_copy(update={"value": Decimal("999")}),)}
        )
    with pytest.raises(ProfileAccessRefusedError):
        project_historical_filing_content(record, changed)


def _unresolved_outcome() -> RegistryCalculationUnresolvedOutcome:
    return RegistryCalculationUnresolvedOutcome(
        casilla_id=validated_casilla_id("02", surface="saved filing test"),
        reason=RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
        formula_id="saved-formula",
        op="irnr_resolve_tipo_gravamen",
        operand_refs=("binding:tipo_renta",),
        operand_casilla_refs=(validated_casilla_id("01", surface="saved filing test"),),
        operand_values=(Decimal("7.125"),),
        legal_refs=("saved-law",),
        source_refs=("saved-publication",),
        context={"tipo_renta": "02", "country": "FR", "filing_year": str(_FILING_YEAR)},
    )


def _revision_with_rows_and_an_unresolved_outcome() -> CalculationRevision:
    candidate = _revision().model_copy(
        update={
            "detail_rows": (
                Modelo184MemberRow(nif="11111111A", porcentaje=Decimal("100"), importe=Decimal("10000"), clave="D"),
            ),
            "unresolved_outcomes": (_unresolved_outcome(),),
        }
    )
    return candidate.model_copy(
        update={"calculation_revision_id": derive_calculation_revision_id_from_revision(candidate)}
    )


def test_saved_rows_and_unresolved_outcomes_are_released_as_declared_fields_and_never_as_a_json_string() -> None:
    revision = _revision_with_rows_and_an_unresolved_outcome()
    _unit, source_record = source()
    record = source_record.model_copy(
        update={
            "calculation_revision_id": revision.calculation_revision_id,
            "filing_record_id": derive_filing_record_id(
                work_unit_id=revision.work_unit_id,
                calculation_revision_id=revision.calculation_revision_id,
                filed_by=source_record.filed_by,
            ),
        }
    )

    historical = project_historical_filing_content(record, revision)

    (row,) = historical.detail_rows
    declared = [name for name in Modelo184MemberRow.model_fields if name != "row_type"]
    assert (row.index, row.row_type) == (1, revision.detail_rows[0].row_type)
    assert [field.key for field in row.fields] == declared
    values = {field.key: field.value for field in row.fields}
    assert (values["nif"], values["porcentaje"], values["importe"], values["clave"]) == (
        "11111111A",
        "100",
        "10000",
        "D",
    )
    (outcome,) = historical.unresolved_outcomes
    assert outcome == ModeloHistoricalUnresolvedProjection(
        casilla_id=validated_casilla_id("02", surface="saved filing test"),
        reason=RegistryUnresolvedOutcomeReason.M210_CONVENIO_RATE_MISSING,
        formula_id="saved-formula",
        op="irnr_resolve_tipo_gravamen",
        operand_refs=("binding:tipo_renta",),
        operand_casilla_refs=(validated_casilla_id("01", surface="saved filing test"),),
        operand_values=("7.125",),
        legal_refs=("saved-law",),
        source_refs=("saved-publication",),
        context=(
            ModeloHistoricalContextEntryProjection(name="country", value="FR"),
            ModeloHistoricalContextEntryProjection(name="filing_year", value=str(_FILING_YEAR)),
            ModeloHistoricalContextEntryProjection(name="tipo_renta", value="02"),
        ),
    )
    released = historical.model_dump_json()
    assert "payload_json" not in released
    assert ModeloHistoricalFilingContentProjection.model_validate_json(released) == historical


def test_the_historical_content_schema_declares_every_row_and_outcome_field_and_no_opaque_text() -> None:
    schema = ModeloHistoricalFilingContentProjection.model_json_schema()
    definitions = schema["$defs"]

    assert "payload_json" not in json.dumps(schema)
    assert schema["properties"]["detail_rows"]["items"] == {"$ref": "#/$defs/ModeloCalculationDetailSnapshot"}
    assert set(definitions["ModeloCalculationDetailSnapshot"]["properties"]) == {"index", "row_type", "fields"}
    assert set(definitions["ModeloCalculationDetailField"]["properties"]) == {"key", "value"}
    assert set(definitions["ModeloHistoricalUnresolvedProjection"]["properties"]) == {
        "casilla_id",
        "reason",
        "formula_id",
        "op",
        "operand_refs",
        "operand_casilla_refs",
        "operand_values",
        "legal_refs",
        "source_refs",
        "context",
    }
    # The saved outcome declares these same fields, so a field it gains fails
    # here until the projection is read against it.
    assert set(definitions["ModeloHistoricalUnresolvedProjection"]["properties"]) == set(
        RegistryCalculationUnresolvedOutcome.model_fields
    )
    assert set(definitions["ModeloHistoricalContextEntryProjection"]["properties"]) == {"name", "value"}


def test_an_unresolved_outcome_context_that_repeats_or_misorders_a_name_is_refused() -> None:
    outcome = ModeloHistoricalUnresolvedProjection.from_outcome(_unresolved_outcome())

    with pytest.raises(ValidationError):
        ModeloHistoricalUnresolvedProjection.model_validate(
            {**outcome.model_dump(), "context": tuple(reversed(outcome.model_dump()["context"]))}
        )


def _saved_content(values: dict[str, str], *, registry_revision: str = f"saved-{_FILING_YEAR}"):
    revision = _revision()
    amounts = {validated_casilla_id(key): Decimal(value) for key, value in values.items()}
    candidate = revision.model_copy(
        update={
            "casilla_values": amounts,
            "observations": tuple(
                CasillaObservation(
                    casilla_id=key, value=value, legal_refs=("saved-law",), source_refs=("saved-source",)
                )
                for key, value in amounts.items()
            ),
            "registry_snapshot_ref": revision.registry_snapshot_ref.model_copy(
                update={"revision_id": registry_revision}
            ),
        }
    )
    candidate = candidate.model_copy(
        update={"calculation_revision_id": derive_calculation_revision_id_from_revision(candidate)}
    )
    _unit, record = source()
    record = record.model_copy(
        update={
            "calculation_revision_id": candidate.calculation_revision_id,
            "filing_record_id": derive_filing_record_id(
                work_unit_id=candidate.work_unit_id,
                calculation_revision_id=candidate.calculation_revision_id,
                filed_by=record.filed_by,
            ),
        }
    )
    return project_historical_filing_content(record, candidate)


def test_saved_scalar_comparison_preserves_zero_absence_and_exact_values_without_arithmetic() -> None:
    base = _saved_content({"01": "100", "02": "0", "03": "3"})
    selected = _saved_content({"01": "150", "02": "0", "04": "0"})

    result = compare_historical_filing_content(selected, base, base_filing_record_id="a" * 64)

    assert result.availability == "available"
    assert tuple((row.casilla_id, row.base_value, row.selected_value, row.change) for row in result.rows) == (
        ("01", "100", "150", "changed"),
        ("02", "0", "0", "unchanged"),
        ("03", "3", None, "removed"),
        ("04", None, "0", "added"),
    )
    assert base.observations[0].value == "100"
    assert selected.observations[0].value == "150"


@pytest.mark.parametrize("unavailable", ("no_base", "missing_base", "missing_content", "different_registry_revision"))
def test_saved_comparison_never_pairs_unavailable_or_cross_revision_content(unavailable: str) -> None:
    selected = _saved_content({"01": "150"})
    base = _saved_content({"01": "100"})
    base_id = "a" * 64
    if unavailable == "no_base":
        base_id = None
    elif unavailable == "missing_base":
        base = None
    elif unavailable == "missing_content":
        base = ModeloHistoricalFilingContentProjection(calculation_revision_id="b" * 64, availability="missing")
    else:
        base = _saved_content({"01": "100"}, registry_revision=f"different-{_FILING_YEAR}")

    result = compare_historical_filing_content(selected, base, base_filing_record_id=base_id)

    assert result.availability == unavailable
    assert result.rows == ()
