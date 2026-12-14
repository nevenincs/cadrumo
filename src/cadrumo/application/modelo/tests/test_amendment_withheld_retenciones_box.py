"""A correction of a Modelo 130 whose retenciones were never known keeps box 06 and what it feeds empty.

The retenciones of the window reach box 06 through the governed routing fact,
not through a casilla binding. A third-quarter calculation that could not place
them (no imputation criterion) saved box 06 and box 07 without a value. A
correction of the income box replays that declaration without reading today's
ledger, so the retenciones stay unknown: box 07, which subtracts box 06, cannot
be worked out, and the correction is refused naming the retenciones it waits on
rather than completed from a zero in box 06. A filer who states the retenciones
in the correction, as a figure for box 06 or as the retenciones binding the
routing writes to box 06, gives box 06 its value and box 07 follows.

Each case uses the published Modelo 130 revision and its routing in force for
every supported year of the registry envelope; the expected figures are plain
arithmetic of the stated amounts (RIRPF art. 110.1.a and 110.3).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.binding_grade_cap_reach import snapshot_output_redirects
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.identifiers import canonical_decimal_string
from ....domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionState,
    derive_calculation_revision_id,
)
from ..calculation_helpers import calculate_amendment

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_AT = datetime(1980, 4, 20, tzinfo=UTC)
_WITHHOLDING = "modelo-130-actividad-economica-retenciones-cumulative"


def _box(token: str) -> CasillaId:
    return validated_casilla_id(token)


def _withheld_third_quarter(snapshot: RegistrySnapshot, operation: PinnedAuthorityOperation) -> CalculationRevision:
    """The saved third quarter: income 3.000,00 and gastos 0 stated, retenciones never placed."""
    inputs = {_box(key): Decimal("0") for key in ("16", "18", "rendimiento-neto-reducible-art-32-1")}
    inputs.update({_box("01"): Decimal("3000"), _box("gastos-deducibles-previos"): Decimal("0")})
    bindings = {
        "modelo-130-actividad-economica-ingresos-cumulative": Decimal("3000"),
        "modelo-130-actividad-economica-gastos-cumulative": Decimal("0"),
        "modelo-130-volumen-ingresos-agrario": Decimal("0"),
        "modelo-130-retenciones-agrarias": Decimal("0"),
        "modelo-130-pagos-fraccionados-anteriores": Decimal("0"),
        "modelo-130-resultados-negativos-anteriores": Decimal("0"),
        "irpf.previous_year_economic_activity_net_income": Decimal("30000"),
    }
    enum = {"modelo-130-estimacion-directa-modalidad": "directa_simplificada"}
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=bindings,
        enum_binding_values=enum,
        date_context={},
        unresolved_binding_ids=(_WITHHOLDING,),
        redirected_binding_casillas=snapshot_output_redirects(snapshot, authority=operation),
    )
    assert _box("06") not in result.values
    saved_inputs = {key: canonical_decimal_string(value) for key, value in inputs.items()}
    saved_bindings = {**{key: canonical_decimal_string(value) for key, value in bindings.items()}, **enum}
    return CalculationRevision(
        calculation_revision_id=derive_calculation_revision_id(
            work_unit_id="b" * 64,
            input_values_by_casilla_id=saved_inputs,
            binding_overrides=saved_bindings,
            casilla_values=result.values,
            source_provenance=(),
            filing_instance_evidence=None,
            operator_layer=None,
        ),
        work_unit_id="b" * 64,
        registry_snapshot_ref=snapshot.snapshot_ref,
        state=CalculationRevisionState.BORRADOR,
        input_values_by_casilla_id=saved_inputs,
        binding_overrides=saved_bindings,
        casilla_values=result.values,
        observations=result.observations,
        operator_layer=None,
        filing_instance_evidence=None,
        source_provenance=(),
        created_at=_AT,
        updated_at=_AT,
    )


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_correcting_the_income_with_unknown_retenciones_is_refused_not_completed_from_zero(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    snapshot = operation.snapshot("130", filing_year=year, period="3T")
    source = _withheld_third_quarter(snapshot, operation)

    with pytest.raises(RegistryValidationError) as refused:
        calculate_amendment(
            operation=operation,
            source_revision=source,
            overrides={_box("01"): Decimal("4000")},
            prior_paid_values={},
            snapshot=snapshot,
        )

    assert refused.value.translated_message == "errors.calc.formula_recalculation_binding_unrecorded"
    context = refused.value.context
    assert context is not None
    assert str(context["binding_ids"]).split(", ") == [_WITHHOLDING]
    assert "07" in str(context["casilla_ids"]).split(", ")


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_retenciones_typed_in_the_correction_give_box_06_and_box_07_their_figures(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    snapshot = operation.snapshot("130", filing_year=year, period="3T")
    source = _withheld_third_quarter(snapshot, operation)

    corrected = calculate_amendment(
        operation=operation,
        source_revision=source,
        overrides={_box("06"): Decimal("120")},
        prior_paid_values={},
        snapshot=snapshot,
    )

    values = corrected.casilla_values
    assert values[_box("06")] == Decimal("120")
    # Box 07 is box 04 (20 % of box 03) less boxes 05 and 06.
    assert values[_box("07")] == values[_box("04")] - values[_box("05")] - Decimal("120")


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_retenciones_stated_as_their_binding_reach_box_06_through_the_routing(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    snapshot = operation.snapshot("130", filing_year=year, period="3T")
    source = _withheld_third_quarter(snapshot, operation)

    corrected = calculate_amendment(
        operation=operation,
        source_revision=source,
        overrides={_box("01"): Decimal("4000")},
        prior_paid_values={},
        snapshot=snapshot,
        binding_overrides={_WITHHOLDING: "120"},
    )

    values = corrected.casilla_values
    assert values[_box("01")] == Decimal("4000")
    assert values[_box("06")] == Decimal("120")
    assert values[_box("07")] == values[_box("04")] - values[_box("05")] - Decimal("120")
