"""Only a source read as outside the support envelope may carry a registry-derived period without coordinates."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.period import Period
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ..reconciliation import IvaCompensationAuthoritySource

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_FLOOR = filing_year_envelope().floor
_CAPTURED_AT = datetime(_FLOOR, 1, 2, tzinfo=UTC)
#: The quarter just below the support floor, the one a stated boundary balance is read for.
_PERIOD = Period.from_year_and_code(_FLOOR - 1, "4T")


def _source(*, kind: str = "local_recurrence", outside: bool, periods: tuple[Period, ...] = (_PERIOD,)) -> object:
    return IvaCompensationAuthoritySource.model_validate(
        {
            "source_kind": kind,
            "amount": Decimal("150"),
            "source_locator": f"declared-opening-balance:303:{_PERIOD.filing_year}:4T",
            "captured_at": _CAPTURED_AT,
            "source_modelo": "303",
            "source_filing_year": _PERIOD.filing_year,
            "source_periods": periods,
            "registry_snapshot_refs": (),
            "source_period_outside_support": outside,
        }
    )


def test_a_stated_boundary_balance_carries_its_one_period_without_coordinates() -> None:
    source = _source(outside=True)

    assert isinstance(source, IvaCompensationAuthoritySource)
    assert source.registry_snapshot_refs == ()


def test_a_local_recurrence_not_read_as_outside_the_envelope_needs_its_coordinates() -> None:
    with pytest.raises(ValidationError, match="coordinates"):
        _source(outside=False)


@pytest.mark.parametrize("kind", ["filed_history_observation", "local_calculation", "taxpayer_override"])
def test_only_a_local_recurrence_may_lie_outside_the_envelope(kind: str) -> None:
    with pytest.raises(ValidationError, match="local recurrence"):
        _source(kind=kind, outside=True)


def test_a_source_outside_the_envelope_names_its_one_period() -> None:
    with pytest.raises(ValidationError, match="one period"):
        _source(outside=True, periods=())
