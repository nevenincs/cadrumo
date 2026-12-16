"""A Modelo 303 balance stated for a period below the support floor is recorded and carried like any other."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Never

import pytest

from ....core.iva_compensation_provenance import IvaCompensationStateProvenance
from ....core.modelo import Modelo
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.relations import RegistryFoldRequirement
from ....domain.calculations.registry.schema_references import RegistrySnapshotRef
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva_compensation.carry_forward import IvaCompensationPeriodState
from ...modelo.iva_wallet_prior_period import _operator_declared_carry_evidence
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


def test_a_balance_stated_without_a_design_two_years_below_the_floor_is_usable(
    operation: PinnedAuthorityOperation,
) -> None:
    period = _period()
    seeded = seed_iva_compensation_period(
        taxpayer_nif=_TAXPAYER, period=period, amount=_AMOUNT, repository=_History(), operation=operation
    )
    stated = IvaCompensationPeriodState(
        taxpayer_nif=_TAXPAYER,
        provenance=IvaCompensationStateProvenance.OPERATOR_SEED,
        filing_year=period.filing_year,
        period=period,
        registry_snapshot_ref=None,
        presented_at=datetime.combine(period.end_date, datetime.min.time(), tzinfo=UTC),
        generated_amount=Decimal("0"),
        available_end_amount=_AMOUNT,
        source_observation_key=seeded.source_observation_key,
    )
    requirement = RegistryFoldRequirement(
        source_modelo=Modelo("303").value,
        filing_year=period.filing_year,
        periods=(_CODE,),
        source_casilla_ids=("synthetic-casilla",),
        legal_refs=("ley-37-1992:art-99",),
        source_refs=("aeat-modelo-303-procedure",),
    )

    evidence = _operator_declared_carry_evidence(stated, requirement=requirement, source_period=period)

    assert evidence.recurrence is not None
    assert evidence.recurrence.amount == _AMOUNT
    assert evidence.recurrence.source_period_outside_support is True
