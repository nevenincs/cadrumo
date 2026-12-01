"""Record text a spreadsheet program would run as a formula is kept as words."""

import pytest

from ..spreadsheet_text import is_formula_like, neutralise_csv_text

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.mark.parametrize("text", ('=HYPERLINK("x")', "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd"))
def test_formula_like_text_gains_the_text_mark_in_a_delimited_file(text: str) -> None:
    assert is_formula_like(text)
    assert neutralise_csv_text(text) == "'" + text


@pytest.mark.parametrize("text", ("", "Material de oficina", "-12.50", "-1.234,56", "+34", "Casilla 29", "100"))
def test_words_and_plain_numbers_are_left_as_written(text: str) -> None:
    assert not is_formula_like(text)
    assert neutralise_csv_text(text) == text
