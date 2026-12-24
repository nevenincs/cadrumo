"""Request decimal text admits every conforming spelling and holds one canonical form."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator

from ..request_text import (
    DECIMAL_TEXT_PATTERN,
    RequestDecimalText,
    ThousandsReadingError,
    canonical_request_decimal,
    canonical_request_share,
    request_decimal_text,
    require_request_decimal,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


class _Request(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)

    amount: RequestDecimalText
    delta: RequestDecimalText | None = None

    @field_validator("amount")
    @classmethod
    def _cents(cls, value: str, info: ValidationInfo) -> str:
        return canonical_request_decimal(
            value,
            field_name=info.field_name or "amount",
            signed=False,
            max_fraction_digits=2,
            negative_refusal="{field} must not be negative",
        )

    @field_validator("delta")
    @classmethod
    def _signed(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        return canonical_request_decimal(value, field_name=info.field_name or "delta", signed=True)


@pytest.mark.parametrize(
    ("typed", "held"),
    [
        ("0.0", "0"),
        ("0", "0"),
        ("2695.50", "2695.5"),
        ("2695.5", "2695.5"),
        ("2695.05", "2695.05"),
        ("100", "100"),
        ("100.00", "100"),
    ],
)
def test_a_conforming_spelling_is_held_in_its_canonical_form(typed: str, held: str) -> None:
    assert _Request(amount=typed).amount == held


def test_the_held_form_is_one_a_second_validation_leaves_unchanged() -> None:
    first = _Request(amount="2695.50").amount

    assert _Request(amount=first).amount == first


@pytest.mark.parametrize("typed", ["1.000", "12.345"])
def test_a_thousands_looking_or_over_precise_amount_is_refused_where_cents_are_the_cap(typed: str) -> None:
    with pytest.raises(ValueError, match="amount must use canonical decimal text"):
        _Request(amount=typed)


@pytest.mark.parametrize("typed", ["1,5", "1e3", "+5", "", " ", "NaN", "1 000", " 5", "5 "])
def test_text_outside_the_grammar_is_refused(typed: str) -> None:
    with pytest.raises(ValueError):
        _Request(amount=typed)


def test_a_negative_value_on_an_unsigned_field_names_its_own_refusal() -> None:
    with pytest.raises(ValueError, match="amount must not be negative"):
        _Request(amount="-1")


def test_a_signed_field_keeps_the_sign() -> None:
    assert _Request(amount="1", delta="-5.10").delta == "-5.1"


def test_a_value_that_is_not_text_is_refused_by_the_type_not_coerced() -> None:
    with pytest.raises(ValueError, match="string"):
        _Request.model_validate({"amount": 5})


def test_text_beyond_the_decimal_length_bound_is_refused() -> None:
    with pytest.raises(ValueError):
        _Request(amount="1" * 129)


def test_the_schema_advertises_the_pattern_every_held_form_satisfies() -> None:
    properties = _Request.model_json_schema()["properties"]

    assert properties["amount"]["pattern"] == DECIMAL_TEXT_PATTERN
    for typed in ("0.0", "2695.50", "100"):
        assert re.fullmatch(DECIMAL_TEXT_PATTERN, _Request(amount=typed).amount)
    assert re.fullmatch(DECIMAL_TEXT_PATTERN, _Request(amount="1", delta="-5.10").delta or "")


@pytest.mark.parametrize("typed", ["84.500", "84.505", "1.000", "-84.500"])
def test_a_point_that_may_separate_thousands_is_a_refusal_of_its_own(typed: str) -> None:
    with pytest.raises(ThousandsReadingError, match="amount must use canonical decimal text"):
        canonical_request_decimal(typed, field_name="amount", signed=True, max_fraction_digits=2)


@pytest.mark.parametrize("typed", ["1084.505", "84.5055", "84,50"])
def test_other_refused_text_is_not_said_to_read_as_thousands(typed: str) -> None:
    with pytest.raises(ValueError, match="amount must use canonical decimal text") as refused:
        canonical_request_decimal(typed, field_name="amount", signed=True, max_fraction_digits=2)

    assert not isinstance(refused.value, ThousandsReadingError)


@pytest.mark.parametrize(("typed", "held"), [("0.50", "0.5"), ("0.500", "0.5"), ("1.00", "1"), ("0", "0")])
def test_a_share_is_held_in_its_canonical_form(typed: str, held: str) -> None:
    assert canonical_request_share(typed, field_name="share", refusal="{field} is no share") == held


@pytest.mark.parametrize("typed", ["1.01", "-0.5", "50%", "0,5"])
def test_what_is_no_share_of_one_is_refused(typed: str) -> None:
    with pytest.raises(ValueError, match="share is no share"):
        canonical_request_share(typed, field_name="share", refusal="{field} is no share")


@pytest.mark.parametrize("typed", ["84.50", "84.5", "0", "-2.00", "1.2340", "0.333"])
def test_kept_text_that_reads_one_way_comes_back_as_written(typed: str) -> None:
    assert require_request_decimal(typed, field_name="amount") == typed


@pytest.mark.parametrize("typed", ["84.500", "84.505", "-1.234"])
def test_kept_text_with_a_possible_thousands_point_is_refused_and_says_three_decimals_are_read(typed: str) -> None:
    with pytest.raises(ThousandsReadingError) as refused:
        require_request_decimal(typed, field_name="amount")

    assert refused.value.takes_three_decimals
    with pytest.raises(ThousandsReadingError) as refused_in_cents:
        canonical_request_decimal(typed, field_name="amount", signed=True, max_fraction_digits=2)
    assert not refused_in_cents.value.takes_three_decimals


@pytest.mark.parametrize("typed", ["84,50", "1E+3", "+1", "nan"])
def test_kept_text_outside_the_grammar_is_refused(typed: str) -> None:
    with pytest.raises(ValueError, match="amount must use canonical decimal text"):
        require_request_decimal(typed, field_name="amount")


@pytest.mark.parametrize(
    ("value", "text"), [("1.234", "1.2340"), ("84.500", "84.5000"), ("84.50", "84.50"), ("0.125", "0.125")]
)
def test_a_known_number_is_written_as_text_a_request_reads_back(value: str, text: str) -> None:
    written = request_decimal_text(Decimal(value))

    assert written == text
    assert Decimal(require_request_decimal(written, field_name="amount")) == Decimal(value)


def test_the_canonical_form_of_three_decimals_is_taken_again() -> None:
    held = canonical_request_decimal("1.23400", field_name="rate", signed=False)

    assert held == "1.2340"
    assert canonical_request_decimal(held, field_name="rate", signed=False) == held
