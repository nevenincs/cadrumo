"""Record text a spreadsheet program would run as a formula is kept as words."""

import re

import pytest

from ..spreadsheet_text import is_formula_like, neutralise_csv_text

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_FORMULA_LEADS = "=+-@\t\r"

# Independent expectations for the delimited-file encoding, written out by hand rather than derived.
_EXPECTED_ENCODINGS = (
    ("", ""),
    ("x", "x"),
    ("a=b", "a=b"),
    ("=1", "'=1"),
    ("+1+1", "'+1+1"),
    ("-2+3", "'-2+3"),
    ("@SUM(A1:A2)", "'@SUM(A1:A2)"),
    ("\t=1", "'\t=1"),
    ("\r=1", "'\r=1"),
    ("\n=1", "'\n=1"),
    ("  =1+1", "'  =1+1"),
    ("'=1", "''=1"),
    ("''=1", "'''=1"),
    ("'\t=1", "''\t=1"),
    ("'", "'"),
    ("''", "''"),
    ("'x", "'x"),
    ("-5", "-5"),
    ("+3", "+3"),
    ("-12.50", "-12.50"),
    ("-1.234,56", "-1.234,56"),
    ("'-5", "'-5"),
    ("-", "'-"),
    ("- 5", "'- 5"),
    ("-5.", "'-5."),
    ("--5", "'--5"),
    (" ", " "),
    (" plain", " plain"),
)


def _decode(encoded: str) -> str:
    """Test-local oracle: undo the single apostrophe the encoding may add.

    The mark was added exactly when the text after all leading apostrophes is not a
    plain number and begins, ignoring leading whitespace, with a formula lead.
    """
    core = encoded.lstrip("'")
    if not encoded.startswith("'") or not core:
        return encoded
    if re.fullmatch(r"[+-]?\d(?:[\d.,]*\d)?", core):
        return encoded
    first_visible = core.lstrip()[:1]
    if core[0] in _FORMULA_LEADS or (core != core.lstrip() and first_visible != "" and first_visible in _FORMULA_LEADS):
        return encoded[1:]
    return encoded


@pytest.mark.parametrize("text", ('=HYPERLINK("x")', "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd", "  =1+1", "'=1+1"))
def test_formula_like_text_gains_the_text_mark_in_a_delimited_file(text: str) -> None:
    assert is_formula_like(text)
    assert neutralise_csv_text(text) == "'" + text


@pytest.mark.parametrize(
    "text", ("", "Material de oficina", "-12.50", "-1.234,56", "+34", "Casilla 29", "100", "'quoted", " plain")
)
def test_words_and_plain_numbers_are_left_as_written(text: str) -> None:
    assert not is_formula_like(text)
    assert neutralise_csv_text(text) == text


@pytest.mark.parametrize(("text", "expected"), _EXPECTED_ENCODINGS)
def test_the_encoding_matches_the_written_expectation_and_decodes_back(text: str, expected: str) -> None:
    encoded = neutralise_csv_text(text)

    assert encoded == expected
    assert _decode(encoded) == text


def test_the_encoding_is_injective_across_the_edge_cases() -> None:
    texts = tuple(text for text, _ in _EXPECTED_ENCODINGS)

    assert len({neutralise_csv_text(text) for text in texts}) == len(set(texts))
