"""Modelo 130 box 13 never reads an unstated prior-year net activity income as zero.

Box 13 reduces the payment when the net activity income of the year before was
12.000 euros or less (RIRPF art. 110.3.c). A professional whose activity began
before that year and who has not stated its figure gets no reduction: box 13
takes the fallback the registry declares, the payment is never lowered without
the fact the reduction rests on, and the calculation names box 13 and the
prior-year figure it was left out for, at every supported year of the registry
envelope, the floor included. Only when no
activity was carried on in the year before does the official instruction for
box 13 count that income as zero ("En el supuesto de que en el ejercicio
anterior no se hubiese ejercido actividad económica alguna, se considerará que
la cuantía de los rendimientos netos del ejercicio anterior, son cero"), and
box 13 then carries the 100 euros the scale gives for 9.000 euros or less.

Synthetic records only; real encrypted store, published authority and the
calculation's own source mesh for the first quarter.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo.calculation_bucket_actions import (
    BucketAggregationCalculationResult,
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.ready_profile_support import seed_persona_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440196"
_PRIOR_NET_INCOME = "irpf.previous_year_economic_activity_net_income"


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _first_quarter(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, *, year: int, activity_start: date
) -> BucketAggregationCalculationResult:
    at = datetime(year, 11, 30, 9, tzinfo=UTC)
    seed_persona_profile(
        "intracomunitario-desarrollador",
        bucket_id=_BUCKET,
        at=at,
        facts=(
            UserProfileFact.model_validate(
                {
                    "path": "irpf.activity_income_imputation_criterion",
                    "value": "devengo",
                    "valid_from": date(year, 1, 1),
                    "valid_to": date(year, 12, 31),
                }
            ),
            UserProfileFact(path="censo.activity_start_date", value=activity_start.isoformat()),
        ),
    )
    work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)
    work_unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo="130",
        filing_year=year,
        period=Period.from_year_and_code(year, "1T"),
        revision_id=operation.snapshot("130", filing_year=year, period="1T").revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
        clock=at,
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        bucket_event_repository=events,
    ) as ports:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work_unit.work_unit_id, actor="a", ports=ports, clock=at
        )


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_an_activity_carried_on_last_year_leaves_the_box_13_reduction_out_while_its_figure_is_unstated(
    secure_objects: SecureObjectRepository, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    calculation = _first_quarter(secure_objects, operation, year=year, activity_start=date(year - 2, 2, 1))

    assert calculation.revision.casilla_values["13"] == Decimal("0")
    assert _PRIOR_NET_INCOME in {binding.binding_id for binding in calculation.unresolved_bindings}
    assert ("prior_value_not_applied", _PRIOR_NET_INCOME, "13") in {
        (diagnostic.reason, diagnostic.binding_id, diagnostic.casilla_id)
        for diagnostic in calculation.source_diagnostics
    }


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_no_activity_last_year_counts_its_net_income_as_zero_for_box_13(
    secure_objects: SecureObjectRepository, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    calculation = _first_quarter(secure_objects, operation, year=year, activity_start=date(year, 2, 1))

    assert calculation.revision.casilla_values["13"] == Decimal("100")
    assert _PRIOR_NET_INCOME not in {binding.binding_id for binding in calculation.unresolved_bindings}
