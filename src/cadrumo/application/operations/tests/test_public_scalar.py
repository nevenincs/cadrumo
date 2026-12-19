"""Lossless projection of public scalar values."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from ..public_scalar import PUBLIC_DECIMAL_PATTERN, PublicDecimal, project_scalar, restore_scalar

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.mark.parametrize("decimal_text", ["1.2300", "1E+2", "-0.00"])
def test_project_scalar_preserves_decimal_spelling(decimal_text: str) -> None:
    projected = project_scalar(Decimal(decimal_text))

    assert isinstance(projected, PublicDecimal)
    assert projected.decimal == decimal_text
    restored = restore_scalar(projected)
    assert restored == Decimal(decimal_text)
    assert str(restored) == decimal_text


@pytest.mark.parametrize("value", ["same text", 17, True])
def test_project_scalar_preserves_primitive_identity(value: str | int | bool) -> None:
    assert project_scalar(value) is value


@pytest.mark.parametrize("decimal_text", ["NaN", "Infinity", "-Infinity"])
def test_project_scalar_refuses_non_finite_decimal(decimal_text: str) -> None:
    with pytest.raises(ValidationError):
        project_scalar(Decimal(decimal_text))


def test_public_decimal_schema_states_its_text_rule() -> None:
    schema = PublicDecimal.model_json_schema()["properties"]["decimal"]

    assert schema["pattern"] == PUBLIC_DECIMAL_PATTERN
    assert "thousands separator" in schema["description"]


@pytest.mark.parametrize("decimal_text", ["21.00", "0.25", "-3", "1E+3"])
def test_public_decimal_accepts_the_canonical_texts(decimal_text: str) -> None:
    assert PublicDecimal(decimal=decimal_text).decimal == decimal_text


@pytest.mark.parametrize("decimal_text", ["21,5", "+1", " 1", "1.000,5", "NaN"])
def test_public_decimal_refuses_other_texts(decimal_text: str) -> None:
    with pytest.raises(ValidationError):
        PublicDecimal(decimal=decimal_text)


@pytest.mark.parametrize("decimal_text", ["0E-8", "1.23E+5", "-0", "825.62"])
def test_projected_decimal_output_still_validates(decimal_text: str) -> None:
    projected = project_scalar(Decimal(decimal_text))

    assert PublicDecimal.model_validate(projected.model_dump()) == projected
