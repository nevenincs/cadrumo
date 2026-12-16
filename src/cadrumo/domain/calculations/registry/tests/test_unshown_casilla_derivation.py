"""A box a filed return leaves unshown is read from its own edition's formulas, or stays unknown.

The expected figures are worked by hand from the printed form: casilla 07 is
04 minus 05 minus 06, and casilla 04 is the share of casilla 03 when that is
positive and nothing when it is not.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

import pytest

from .....core.casilla_id import CasillaId, validated_casilla_id
from ..bindings_previous_filing import (
    positive_part_source_casilla_ids,
    resolve_previous_filing_binding_values,
    settled_previous_filing_casillas,
)
from ..errors import RegistryValidationError
from ..schema import ModeloRevision
from ..unshown_casilla_derivation import settled_unshown_casilla
from .authored_editions import filing_year_envelope
from .published_authority import published_snapshot
from .registry_observations import registry_grounded_modelo_observation

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_YEAR = filing_year_envelope().horizon
_PAYMENT = validated_casilla_id("07")
_PAYMENTS_CARRY = "modelo-130-pagos-fraccionados-anteriores"


def _shown(values: Mapping[str, str]) -> dict[CasillaId, Decimal]:
    return {validated_casilla_id(box): Decimal(value) for box, value in values.items()}


def _edition() -> ModeloRevision:
    return published_snapshot("130", filing_year=_YEAR, period="1T").revision


@pytest.mark.parametrize(
    ("shown", "expected"),
    [
        ({"04": "900.00", "05": "0", "06": "150.25"}, "749.75"),
        ({"04": "100.00", "05": "250.00", "06": "30.00"}, "-180.00"),
    ],
)
def test_the_payment_is_worked_out_from_the_three_boxes_it_subtracts(shown: dict[str, str], expected: str) -> None:
    settled = settled_unshown_casilla(_edition(), _shown(shown), _PAYMENT, positive_part_only=False)

    assert settled is not None
    assert settled.value == Decimal(expected)
    assert settled.formula_ids and settled.legal_refs and settled.source_refs


@pytest.mark.parametrize("net_income", ["-1200.00", "0"])
def test_a_return_with_no_positive_net_income_pays_nothing_for_the_carry_that_adds_only_payments(
    net_income: str,
) -> None:
    shown = _shown({"02": "1200.00", "03": net_income})

    settled = settled_unshown_casilla(_edition(), shown, _PAYMENT, positive_part_only=True)

    assert settled is not None
    assert settled.value == Decimal("0")
    # Its exact figure still depends on earlier payments and withholdings the return does not show.
    assert settled_unshown_casilla(_edition(), shown, _PAYMENT, positive_part_only=False) is None


@pytest.mark.parametrize(
    "shown",
    [
        {},
        {"19": "0"},
        {"03": "3000.00"},
        {"03": "3000.00", "05": "0", "06": "0"},
        {"04": "900.00", "05": "0"},
        {"04": "900.00", "06": "0"},
    ],
)
def test_a_return_that_does_not_settle_the_payment_leaves_it_unknown(shown: dict[str, str]) -> None:
    """An earlier payment or withholding left blank is unknown, and a share of income is never restated."""
    assert settled_unshown_casilla(_edition(), _shown(shown), _PAYMENT, positive_part_only=True) is None


def _carry(shown: dict[str, str]) -> Decimal | None:
    target = published_snapshot("130", filing_year=_YEAR, period="2T").revision
    observation = registry_grounded_modelo_observation(
        modelo="130", filing_year=_YEAR, period="1T", casilla_values=_shown(shown)
    )
    settled = settled_previous_filing_casillas(
        target, (observation,), filing_year=_YEAR, period="2T", source_revision=lambda _key: _edition()
    )
    carry_only = target.model_copy(
        update={"bindings": tuple(item for item in target.bindings if item.id == _PAYMENTS_CARRY)}
    )
    return resolve_previous_filing_binding_values(
        carry_only, (observation,), filing_year=_YEAR, period="2T", settled_casillas=settled
    ).get(_PAYMENTS_CARRY)


def test_the_carry_adds_the_worked_out_payment_less_the_housing_deduction() -> None:
    assert _carry({"04": "900.00", "05": "0", "06": "150.25", "16": "60.00"}) == Decimal("689.75")


def test_a_shown_payment_is_never_replaced_by_the_worked_out_one() -> None:
    assert _carry({"04": "900.00", "05": "0", "06": "150.25", "07": "700.00"}) == Decimal("700.00")


def test_the_carry_is_refused_when_the_return_does_not_settle_the_payment() -> None:
    with pytest.raises(RegistryValidationError):
        _carry({"03": "3000.00"})


def test_only_the_payment_is_read_for_its_positive_part() -> None:
    revision = published_snapshot("130", filing_year=_YEAR, period="2T").revision
    by_binding = {item.id: positive_part_source_casilla_ids(item) for item in revision.bindings}

    assert {binding_id: boxes for binding_id, boxes in by_binding.items() if boxes} == {_PAYMENTS_CARRY: (_PAYMENT,)}
