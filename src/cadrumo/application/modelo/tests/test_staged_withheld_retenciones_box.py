"""The staged registry pass leaves a Modelo 130 box 06 empty when its routed retenciones are unknown.

Staged resolvers read current values from the same engine pass calculation
runs. The retenciones reach box 06 through the governed routing fact, so the
staged pass must withhold box 06 exactly as calculation does: without a value
when the routed binding is unresolved, never an unsupplied zero, so box 07
that subtracts it gets no value either; the typed figure when the filer states one. Each case uses the published Modelo 130 revision for every
supported year of the registry envelope.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema import RegistrySnapshot
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ..calculation_source_staging import (
    SourceResolutionRegistryValues,
    materialise_registry_values_for_source_resolution,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_AT = datetime(1980, 4, 20, tzinfo=UTC)
_BUCKET_ID = "55555555-5555-4555-8555-555555550196"
_WITHHOLDING = "modelo-130-actividad-economica-retenciones-cumulative"


def _box(token: str) -> CasillaId:
    return validated_casilla_id(token)


def _work_unit(snapshot: RegistrySnapshot, year: int) -> WorkUnit:
    period = Period.from_year_and_code(year, "3T")
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID,
            modelo=ModeloCode("130"),
            filing_year=year,
            period=period,
            revision_id=snapshot.revision.id,
        ),
        bucket_id=_BUCKET_ID,
        modelo=ModeloCode("130"),
        filing_year=year,
        period=period,
        revision_id=snapshot.revision.id,
        name="130-3T",
        created_at=_AT,
        updated_at=_AT,
    )


def _staged(
    year: int, operation: PinnedAuthorityOperation, casilla_inputs: dict[CasillaId, Decimal]
) -> SourceResolutionRegistryValues:
    snapshot = operation.snapshot("130", filing_year=year, period="3T")
    return materialise_registry_values_for_source_resolution(
        registry_snapshot=snapshot,
        work_unit=_work_unit(snapshot, year),
        casilla_inputs={_box("01"): Decimal("3000"), _box("gastos-deducibles-previos"): Decimal("0"), **casilla_inputs},
        backend_casilla_inputs=None,
        binding_values={
            "modelo-130-actividad-economica-ingresos-cumulative": Decimal("3000"),
            "modelo-130-actividad-economica-gastos-cumulative": Decimal("0"),
            "modelo-130-pagos-fraccionados-anteriores": Decimal("0"),
            "modelo-130-resultados-negativos-anteriores": Decimal("0"),
            "modelo-130-volumen-ingresos-agrario": Decimal("0"),
            "modelo-130-retenciones-agrarias": Decimal("0"),
            "irpf.previous_year_economic_activity_net_income": Decimal("30000"),
        },
        enum_binding_values={"modelo-130-estimacion-directa-modalidad": "directa_simplificada"},
        unresolved_binding_ids=(_WITHHOLDING,),
        operation=operation,
    )


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_unknown_routed_retenciones_leave_box_06_unresolved_in_the_staged_pass(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    staged = _staged(year, operation, {})

    assert _box("06") not in staged.values
    assert _box("07") not in staged.values


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_typed_retenciones_reach_box_06_in_the_staged_pass(year: int, *, operation: PinnedAuthorityOperation) -> None:
    staged = _staged(year, operation, {_box("06"): Decimal("120")})

    assert staged.values[_box("06")] == Decimal("120")
    assert staged.values[_box("07")] == staged.values[_box("04")] - staged.values[_box("05")] - Decimal("120")
