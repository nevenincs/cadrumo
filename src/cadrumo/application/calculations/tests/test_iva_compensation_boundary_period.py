"""A Modelo 303 balance stated for a period below the support floor is recorded and carried like any other."""

from __future__ import annotations

from decimal import Decimal
from typing import Never

import pytest

from ....core.modelo import Modelo
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva_compensation.carry_forward import IvaCompensationPeriodState
from ..iva_compensation_history import seed_iva_compensation_period

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_TAXPAYER = "12345678Z"
_AMOUNT = Decimal("100.00")
_CODE = "1T"


class _History:
    def __init__(self) -> None:
        self.states: dict[Period, IvaCompensationPeriodState] = {}

    def load_period(self, period: Period, *, operation: PinnedAuthorityOperation) -> IvaCompensationPeriodState | None:
        return self.states.get(period)

    def save_period(self, state: IvaCompensationPeriodState) -> None:
        self.states[state.period] = state

    def list_periods(self, *, operation: PinnedAuthorityOperation) -> tuple[IvaCompensationPeriodState, ...]:
        return tuple(self.states.values())

    def to_secure_object_write(
        self, payload: IvaCompensationPeriodState, *, expected_revision_id: str | None = None
    ) -> Never:
        raise AssertionError("a seed is saved directly")

    @property
    def secure_object_repository(self) -> Never:
        raise AssertionError("a seed is saved directly")


def _period() -> Period:
    return Period.from_year_and_code(filing_year_envelope().floor - 2, _CODE)


def test_a_new_seed_below_the_floor_records_a_snapshot_ref_with_the_floor_edition(
    operation: PinnedAuthorityOperation,
) -> None:
    period = _period()
    history = _History()

    state = seed_iva_compensation_period(
        taxpayer_nif=_TAXPAYER, period=period, amount=_AMOUNT, repository=history, operation=operation
    )

    floor_edition = operation.revision_for_context(
        Modelo("303").value, filing_year=filing_year_envelope().floor, period=_CODE
    )
    assert state.registry_snapshot_ref == RegistrySnapshotRef(
        modelo=Modelo("303").value, revision_id=floor_edition.id, modelo_year=period.filing_year, period=_CODE
    )
    assert history.states == {period: state}
