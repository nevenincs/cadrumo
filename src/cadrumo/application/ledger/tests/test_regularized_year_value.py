"""A movement names the earlier ejercicio it regularises, or the statement is refused."""

from __future__ import annotations

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from ....domain.transactions.errors import TransactionRegularizedYearError
from ..regularization import regularized_year_value

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_MOVEMENT_YEAR = filing_year_envelope().horizon


def test_an_earlier_year_is_kept() -> None:
    assert regularized_year_value(f" {_MOVEMENT_YEAR - 1} ", movement_year=_MOVEMENT_YEAR) == _MOVEMENT_YEAR - 1


def test_a_blank_statement_clears_the_year() -> None:
    assert regularized_year_value("  ", movement_year=_MOVEMENT_YEAR) is None


@pytest.mark.parametrize("offset", [0, 1])
def test_the_movements_own_year_or_a_later_one_is_refused(offset: int) -> None:
    with pytest.raises(TransactionRegularizedYearError):
        regularized_year_value(str(_MOVEMENT_YEAR + offset), movement_year=_MOVEMENT_YEAR)


@pytest.mark.parametrize("value", ["last year", "99", "12345"])
def test_a_statement_that_is_no_four_digit_year_is_refused(value: str) -> None:
    with pytest.raises(TransactionRegularizedYearError):
        regularized_year_value(value, movement_year=_MOVEMENT_YEAR)
