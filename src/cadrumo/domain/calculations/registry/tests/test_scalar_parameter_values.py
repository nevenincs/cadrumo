"""Scalar registry parameters carry dated values before runtime lookup."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

import pytest
from pydantic import ValidationError

from ..formula_runtime_ops import resolve_dated_value, resolve_parameter
from ..schema_formula import DatedValue, ParameterDefinition
from .authored_editions import filing_year_envelope

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_ScalarParameterType = Literal["decimal", "money", "integer", "ratio", "text", "boolean"]
_YEAR = filing_year_envelope().horizon
_LEGAL_REF = "ley-35-2006:art-63"
_SOURCE_REF = "aeat-renta-2024-manual-parte1"


def _parameter(data_type: _ScalarParameterType, *, values: tuple[DatedValue, ...]) -> ParameterDefinition:
    return ParameterDefinition(
        id=f"test-{data_type}-parameter",
        data_type=data_type,
        unit="eur",
        values=values,
        legal_refs=(_LEGAL_REF,),
        source_refs=(_SOURCE_REF,),
    )


@pytest.mark.parametrize("data_type", ["decimal", "money", "integer", "ratio", "text", "boolean"])
def test_scalar_parameter_schema_refuses_an_empty_dated_value_table(data_type: _ScalarParameterType) -> None:
    """The authority rejects the shape the runtime cannot resolve."""
    with pytest.raises(ValidationError, match=rf"parameter 'test-{data_type}-parameter' has no dated values"):
        _parameter(data_type, values=())


def test_populated_scalar_parameter_resolves_through_the_runtime_contract() -> None:
    """A valid authority row remains directly resolvable for its date axis."""
    parameter = _parameter(
        "ratio",
        values=(
            DatedValue(
                value=Decimal("19"),
                date_axis="devengo_date",
                valid_from=date(_YEAR, 1, 1),
                valid_to=date(_YEAR, 12, 31),
            ),
        ),
    )

    assert resolve_parameter(parameter, {"devengo_date": date(_YEAR, 6, 30)}) == Decimal("19")


def _two_editions() -> ParameterDefinition:
    return _parameter(
        "ratio",
        values=(
            DatedValue(
                value=Decimal("19"),
                date_axis="devengo_date",
                valid_from=date(_YEAR - 1, 1, 1),
                valid_to=date(_YEAR - 1, 12, 31),
            ),
            DatedValue(
                value=Decimal("21"),
                date_axis="devengo_date",
                valid_from=date(_YEAR, 1, 1),
                valid_to=date(_YEAR, 12, 31),
            ),
        ),
    )


def test_a_date_before_every_dated_value_is_answered_by_the_earliest() -> None:
    resolved = resolve_dated_value(_two_editions(), {"devengo_date": date(_YEAR - 2, 6, 30)})

    assert resolved.value == Decimal("19")
    assert resolved.valid_from == date(_YEAR - 1, 1, 1)


def test_a_date_after_every_dated_value_is_answered_by_the_latest() -> None:
    resolved = resolve_dated_value(_two_editions(), {"devengo_date": date(_YEAR + 1, 6, 30)})

    assert resolved.value == Decimal("21")
    assert resolved.valid_to == date(_YEAR, 12, 31)
