"""A workbook date cell shows the day in the order a reader of the workbook's language writes it."""

import pytest

from .....core.external_constants import OutputLanguage
from .. import number_formats
from ..number_formats import date_format

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.mark.parametrize(
    ("language", "pattern"),
    (
        (OutputLanguage.ES, "dd/mm/yyyy"),
        (OutputLanguage.CA, "dd/mm/yyyy"),
        (OutputLanguage.EN, "dd/mm/yyyy"),
        (OutputLanguage.HU, "yyyy.mm.dd."),
    ),
)
def test_each_language_has_its_written_date_order(language: OutputLanguage, pattern: str) -> None:
    assert date_format(language) == pattern


def test_the_spanish_locale_workbook_shows_spanish_dates() -> None:
    assert date_format(number_formats.WORKBOOK_LANGUAGE) == "dd/mm/yyyy"
