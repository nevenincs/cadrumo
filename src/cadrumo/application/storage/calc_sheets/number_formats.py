"""Numeric display policy shared by form, scenario and saved-review workbooks.

Patterns use spreadsheet grammar, not localized separators. Sheets renders them
under the Spanish workbook locale; XLSX adds the Spanish locale qualifier.
Formatting never changes the stored magnitude or turns missing values into zero.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal

from ....core.external_constants import OutputLanguage

WORKBOOK_LOCALE: Final[str] = "es_ES"
#: The language a workbook laid out for the Spanish workbook locale shows its dates in.
WORKBOOK_LANGUAGE: Final[OutputLanguage] = OutputLanguage.ES
XLSX_NUMBER_LOCALE: Final[str] = "[$-C0A]"

#: How a date cell shows the stored day, in the order a reader of each language
#: writes it. The cell keeps a date value, so a spreadsheet still sorts by day.
_DATE_FORMATS: Final[Mapping[OutputLanguage, str]] = MappingProxyType(
    {
        OutputLanguage.ES: "dd/mm/yyyy",
        OutputLanguage.CA: "dd/mm/yyyy",
        OutputLanguage.EN: "dd/mm/yyyy",
        OutputLanguage.HU: "yyyy.mm.dd.",
    }
)

type NumericFormatKind = Literal["money", "integer", "decimal", "percentage"]


def numeric_format(data_type: str, *, currency: str | None = "EUR") -> tuple[NumericFormatKind, str] | None:
    """Select display by declared semantics, never by Python numeric type.

    Registry ratios have mixed scales, so they deliberately receive no percent
    multiplier. Only an explicitly fractional percentage uses spreadsheet `%`.
    An unknown currency must not acquire an invented euro denomination.
    """
    if data_type == "money":
        return "money", '#,##0.00" €"' if currency == "EUR" else "#,##0.00"
    if data_type == "integer":
        return "integer", "#,##0"
    if data_type == "year":
        return "integer", "0"
    if data_type == "ratio":
        return "decimal", "0.00####"
    if data_type in {"decimal", "float"}:
        return "decimal", "#,##0.############"
    if data_type == "percentage":
        return "percentage", "0.00####%"
    return None


def date_format(language: OutputLanguage) -> str:
    """The date cell pattern for a workbook shown in ``language``."""
    return _DATE_FORMATS[language]
