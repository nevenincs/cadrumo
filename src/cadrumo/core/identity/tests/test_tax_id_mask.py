"""The person-facing mask of a tax identifier shows only its last four characters."""

from __future__ import annotations

import pytest

from ..tax_id import TAX_ID_MASK, mask_tax_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12345678Z", f"{TAX_ID_MASK}678Z"),
        (" x0001500m ", f"{TAX_ID_MASK}500M"),
        ("B-1234567-4", f"{TAX_ID_MASK}5674"),
    ],
)
def test_only_the_last_four_characters_are_shown(value: str, expected: str) -> None:
    """The end a person recognises stays; everything before it is replaced."""
    shown = mask_tax_id(value)
    assert shown == expected
    assert value.strip().upper() not in shown


@pytest.mark.parametrize("value", ["", "Z", "678Z"])
def test_a_value_too_short_to_hide_anything_is_masked_entirely(value: str) -> None:
    """Showing four of four characters would show the whole identifier."""
    assert mask_tax_id(value) == TAX_ID_MASK
