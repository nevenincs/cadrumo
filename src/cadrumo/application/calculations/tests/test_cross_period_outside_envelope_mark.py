"""A carry from the previous ejercicio is open to the filer's statement only while nothing is held for it.

The first-quarter Modelo 130 reads the previous ejercicio's net activity income from that
year's Modelo 100, whether or not that year is one of the declared filing years.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ....core.authority_grade import RegistryAuthorityGrade
from ....core.period import Period
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ...modelo.tests.advisory_diagnostic_repositories import EmptyObservationRepository
from ..cross_period_clean_state import (
    attestable_carry_sources,
)
from ..cross_period_models import CrossPeriodDependencyOrigin
from .local_filing_records import presented_locally

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: The carry a first-quarter Modelo 130 reads from the previous ejercicio's Modelo 100.
_BINDING = "irpf.previous_year_economic_activity_net_income"


def _attestable(snapshot, operation, *units):
    return attestable_carry_sources(
        snapshot,
        operation=operation,
        observation_repository=EmptyObservationRepository(),
        filing_catalogue=presented_locally(*units),
    )


def _held(year: int) -> WorkUnit:
    period = Period.from_year_and_code(year, "0A")
    now = datetime(1980, 9, 21, 10, 0, tzinfo=UTC)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id="held-bucket", modelo="100", filing_year=year, period=period, revision_id="held"
        ),
        bucket_id="held-bucket",
        modelo="100",
        filing_year=year,
        period=period,
        revision_id="held",
        name="Renta",
        created_at=now,
        updated_at=now,
    )


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["below-floor", "floor", "floor-plus-one"])
def test_a_source_nothing_is_held_for_is_attestable_and_one_held_is_not(offset: int) -> None:
    year = filing_year_envelope().floor + offset
    with bundled_indexed_authority().operation() as operation:
        snapshot = operation.snapshot("130", filing_year=year, period="1T", grade=RegistryAuthorityGrade.CALCULATION)
        absent = _attestable(snapshot, operation)
        held = _attestable(snapshot, operation, _held(year - 1))

    assert set(absent) == {_BINDING}
    (source,) = absent[_BINDING]
    assert source.origin is CrossPeriodDependencyOrigin.PREVIOUS_FILING_BINDING
    assert (source.source_modelo, source.filing_year, source.period.registry_token) == ("100", year - 1, "0A")
    assert held == {}
