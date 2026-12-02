"""How a casilla value reads for a person, in each output language.

One home for the figure conventions every surface shares: the grouping and
decimal marks of each language, how a money amount, a ratio, a count, a year, a
date, a yes-or-no and a bank account are spelled, and the words that stand in
for a value that is not there. The calculation summary and the modelo editor
both format through here, so a figure never reads one way on screen and another
way in the PDF a filer keeps.

Formatting never rounds. A value keeps every fractional digit it carries; a
money amount with fewer than two places is padded to two, which adds no
precision it did not have. A percentage drops trailing zeros, so one rate has
one spelling whatever scale its source kept. A number whose spelling this module cannot read is
shown exactly as stored rather than guessed at.

Absence is never a figure. :func:`format_casilla_value` has no arm for ``None``:
a caller that holds no value shows :data:`VALUE_ABSENT_LOCALE_KEY` in words,
so "nothing was entered" can never render as a zero.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, Field

from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import DEFAULT_CURRENCY, OutputLanguage
from ...core.i18n.render import lookup_translation
from ...core.iban import mask_iban as mask_iban_text
from ...core.models import STRICT_FROZEN_CONFIG
from .edit_value_grammar import ModeloEditRatioUnit
from .refusal_door_verdicts import registry_defect_verdict

VALUE_TRUE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.value_true"
VALUE_FALSE_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.value_false"
VALUE_ABSENT_LOCALE_KEY: Final[str] = "application.modelo.calculation_summary.value_absent"
_DATE_LOCALE_KEY: Final[str] = "application.modelo.value_date.pattern"
_MONTH_LOCALE_KEYS: Final[tuple[str, ...]] = (
    "application.modelo.value_date.month_01",
    "application.modelo.value_date.month_02",
    "application.modelo.value_date.month_03",
    "application.modelo.value_date.month_04",
    "application.modelo.value_date.month_05",
    "application.modelo.value_date.month_06",
    "application.modelo.value_date.month_07",
    "application.modelo.value_date.month_08",
    "application.modelo.value_date.month_09",
    "application.modelo.value_date.month_10",
    "application.modelo.value_date.month_11",
    "application.modelo.value_date.month_12",
)

SCREEN_MINUS_SIGN: Final[str] = "\u2212"
"""The minus sign figures carry on screen, so a negative amount reads as one."""

_EURO_SUFFIX: Final[str] = "\u00a0\u20ac"
_PERCENT_SUFFIX: Final[str] = "\u00a0%"
_PERCENT_SHIFT: Final[Mapping[ModeloEditRatioUnit, int]] = MappingProxyType(
    {ModeloEditRatioUnit.PERCENT: 0, ModeloEditRatioUnit.FRACTION: 2}
)
"""How far a ratio's decimal point moves to read as a percentage, for each unit the registry lets be known."""
_DECIMAL_TOKEN: Final[re.Pattern[str]] = re.compile(r"^(?P<sign>-?)(?P<integer>\d+)(?:\.(?P<fraction>\d+))?$")


class LocaleNumberFormat(BaseModel):
    """How one language writes a figure."""

    model_config = STRICT_FROZEN_CONFIG

    group_separator: str = Field(min_length=1, max_length=1)
    decimal_separator: str = Field(min_length=1, max_length=1)


LOCALE_NUMBER_FORMATS: Final[Mapping[OutputLanguage, LocaleNumberFormat]] = MappingProxyType(
    {
        OutputLanguage.ES: LocaleNumberFormat(group_separator=".", decimal_separator=","),
        OutputLanguage.CA: LocaleNumberFormat(group_separator=".", decimal_separator=","),
        OutputLanguage.EN: LocaleNumberFormat(group_separator=",", decimal_separator="."),
        # Hungarian groups thousands with a space; a no-break space keeps a figure
        # on one line and extracts as a plain space.
        OutputLanguage.HU: LocaleNumberFormat(group_separator="\u00a0", decimal_separator=","),
    },
)
"""Figure formatting per output language; total over the language axis."""


class ValuePresentationKind(StrEnum):
    """How a casilla's declared data type reads, independent of language."""

    MONEY = "money"
    RATIO = "ratio"
    DECIMAL = "decimal"
    INTEGER = "integer"
    YEAR = "year"
    BOOLEAN = "boolean"
    DATE = "date"
    IBAN = "iban"
    CODE = "code"
    TEXT = "text"


_PRESENTATION_BY_DATA_TYPE: Final[Mapping[str, ValuePresentationKind]] = MappingProxyType(
    {
        "money": ValuePresentationKind.MONEY,
        "ratio": ValuePresentationKind.RATIO,
        "decimal": ValuePresentationKind.DECIMAL,
        "integer": ValuePresentationKind.INTEGER,
        "year": ValuePresentationKind.YEAR,
        "boolean": ValuePresentationKind.BOOLEAN,
        "date": ValuePresentationKind.DATE,
        "iban": ValuePresentationKind.IBAN,
        "nif": ValuePresentationKind.CODE,
        "nif_iva": ValuePresentationKind.CODE,
        "bic": ValuePresentationKind.CODE,
        "period_code": ValuePresentationKind.CODE,
        "country_code": ValuePresentationKind.CODE,
        "ccaa_code": ValuePresentationKind.CODE,
        "province_code": ValuePresentationKind.CODE,
        "postal_code": ValuePresentationKind.CODE,
        "municipality_code": ValuePresentationKind.CODE,
        "text": ValuePresentationKind.TEXT,
        "name": ValuePresentationKind.TEXT,
    },
)
"""The presentation of each registry data type; total over ``CasillaDataType``."""


class UnknownValuePresentationError(InternalInvariantError):
    """A data type has no declared presentation, so no figure is guessed for it."""


def value_presentation_kind(data_type: str) -> ValuePresentationKind:
    """Return how values of one registry data type read, refusing an undeclared type."""
    try:
        return _PRESENTATION_BY_DATA_TYPE[data_type]
    except KeyError:
        raise UnknownValuePresentationError(
            f"no presentation is declared for data type {data_type!r}",
            translated_message="application.modelo.errors.value_presentation_data_type_undeclared",
            context={"data_type": data_type},
            precondition_verdict=registry_defect_verdict("value_presentation_data_type"),
        ) from None


def group_decimal_text(text: str, language: OutputLanguage, *, minus: str = "-") -> str | None:
    """Return a canonical decimal spelling with the language's marks, or ``None``.

    ``text`` is the canonical spelling a revision or report stores: an optional
    ``-``, digits, and an optional ``.`` fraction. Anything else is not a figure
    this function reads, and ``None`` says so instead of guessing.
    """
    match = _DECIMAL_TOKEN.match(text)
    if match is None:
        return None
    number_format = LOCALE_NUMBER_FORMATS[language]
    digits = match["integer"]
    groups: list[str] = []
    while len(digits) > 3:
        groups.insert(0, digits[-3:])
        digits = digits[:-3]
    groups.insert(0, digits)
    grouped = (minus if match["sign"] else "") + number_format.group_separator.join(groups)
    fraction = match["fraction"]
    return grouped if fraction is None else f"{grouped}{number_format.decimal_separator}{fraction}"


def _decimal_text(value: Decimal | int, *, minimum_places: int = 0) -> str:
    """Spell a finite number canonically, padding its fraction to ``minimum_places``."""
    number = Decimal(value)
    if not number.is_finite():
        raise ValueError("a casilla figure must be finite")
    sign, _digits, exponent = number.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("a casilla figure must be finite")
    places = max(-exponent, minimum_places)
    text = f"{abs(number):.{places}f}"
    return f"-{text}" if sign and number != 0 else text


class ValuePresentationCatalogueError(InternalInvariantError):
    """The catalogue carries no words for a value state the screen must show."""


def _catalogue_text(translation_key: str, language: OutputLanguage) -> str:
    """Return one catalogue string, refusing a gap rather than showing its key."""
    text = lookup_translation(translation_key, locale=language.value)
    if text is None:
        raise ValuePresentationCatalogueError(
            f"{translation_key} has no {language.value} text",
            translated_message="application.modelo.errors.catalogue_text_missing_for_language",
            context={"text_id": translation_key, "language": language.value},
            precondition_verdict=registry_defect_verdict("value_presentation_text"),
        )
    return text


def _yes_no(value: bool, language: OutputLanguage) -> str:
    return _catalogue_text(VALUE_TRUE_LOCALE_KEY if value else VALUE_FALSE_LOCALE_KEY, language)


def date_words(value: date, language: OutputLanguage) -> str:
    """A date as the desktop window's medium date reads in ``language``, so no screen shows it two ways."""
    return _catalogue_text(_DATE_LOCALE_KEY, language).format(
        day=value.day, month=_catalogue_text(_MONTH_LOCALE_KEYS[value.month - 1], language), year=value.year
    )


def _format_declared_ratio(
    value: Decimal | int | str | bool | date,
    kind: ValuePresentationKind,
    ratio_unit: ModeloEditRatioUnit | None,
    language: OutputLanguage,
) -> str | None:
    if kind is ValuePresentationKind.RATIO and ratio_unit in _PERCENT_SHIFT:
        return _format_percentage(value, ratio_unit=ratio_unit, language=language)
    return None


def _format_quantity_or_identity(
    value: Decimal | int | str | bool | date,
    kind: ValuePresentationKind,
    language: OutputLanguage,
    mask_iban: bool,
) -> str:
    if kind in {ValuePresentationKind.MONEY, ValuePresentationKind.RATIO, ValuePresentationKind.DECIMAL}:
        return _format_quantity(value, kind=kind, language=language)
    if kind is ValuePresentationKind.INTEGER and isinstance(value, (int, Decimal)):
        return group_decimal_text(_decimal_text(value), language, minus=SCREEN_MINUS_SIGN) or str(value)
    if kind is ValuePresentationKind.IBAN and isinstance(value, str) and mask_iban:
        return mask_iban_text(value)
    return str(value)


def format_casilla_value(
    value: Decimal | int | str | bool | date,
    *,
    data_type: str,
    language: OutputLanguage,
    mask_iban: bool = True,
    ratio_unit: ModeloEditRatioUnit | None = None,
) -> str:
    """Format one present casilla value for a person reading ``language``.

    Money carries two places at least and a euro sign; a ratio whose
    ``ratio_unit`` is known reads as a percentage, a fraction shifted by exactly
    two places, and one whose unit is not declared keeps its bare figure rather
    than guess a hundredfold; a decimal or count keeps its own places and takes
    the language's marks; a year stays four plain digits; a yes-or-no is a
    word; a date is the language's medium date; a bank account is masked to its
    first and last four characters unless ``mask_iban`` is false. Codes and
    text are shown as stored.
    """
    kind = value_presentation_kind(data_type)
    if isinstance(value, bool):
        return _yes_no(value, language)
    if isinstance(value, date):
        return date_words(value, language)
    if kind is ValuePresentationKind.BOOLEAN and isinstance(value, (int, Decimal)) and value in (0, 1):
        return _yes_no(bool(value), language)
    percentage = _format_declared_ratio(value, kind, ratio_unit, language)
    if percentage is not None:
        return percentage
    return _format_quantity_or_identity(value, kind, language, mask_iban)


def money_figure(value: Decimal | int, language: OutputLanguage) -> str:
    """A money amount's figure in ``language``'s marks, two places at least, without a currency mark.

    Padding adds no precision and nothing rounds. A caller naming the currency
    elsewhere (a column, a workbook cell) writes the bare figure.
    """
    text = _decimal_text(value, minimum_places=2)
    return group_decimal_text(text, language, minus=SCREEN_MINUS_SIGN) or text


def _format_quantity(value: object, *, kind: ValuePresentationKind, language: OutputLanguage) -> str:
    """Format a money, ratio or decimal quantity, or show an unreadable spelling as stored."""
    if kind is ValuePresentationKind.MONEY and isinstance(value, (Decimal, int)):
        return f"{money_figure(value, language)}{_EURO_SUFFIX}"
    if isinstance(value, (Decimal, int)):
        text = _decimal_text(value, minimum_places=2 if kind is ValuePresentationKind.MONEY else 0)
    else:
        text = str(value).strip()
        if kind is ValuePresentationKind.MONEY:
            match = _DECIMAL_TOKEN.match(text)
            if match is not None and len(match["fraction"] or "") < 2:
                text = _decimal_text(Decimal(text), minimum_places=2)
    grouped = group_decimal_text(text, language, minus=SCREEN_MINUS_SIGN)
    if grouped is None:
        return text
    return f"{grouped}{_EURO_SUFFIX}" if kind is ValuePresentationKind.MONEY else grouped


def percentage_figure(value: object, ratio_unit: ModeloEditRatioUnit | None) -> Decimal | None:
    """The percentage a ratio states, as every surface writes it; ``None`` when it is not one or cannot be read.

    The decimal point moves by the unit's declared shift, which is exact, and
    trailing zeros are dropped, so a rate stored as ``0`` and one stored as
    ``0.00`` both read ``0 %`` and ``21.00`` reads ``21 %``: one rate, one
    spelling, whatever scale its source kept. No digit that states a value is
    dropped and nothing rounds.
    """
    shift = None if ratio_unit is None else _PERCENT_SHIFT.get(ratio_unit)
    if shift is None or isinstance(value, bool):
        return None
    if isinstance(value, (Decimal, int)):
        number = Decimal(value)
    else:
        text = str(value).strip()
        if _DECIMAL_TOKEN.match(text) is None:
            return None
        number = Decimal(text)
    if not number.is_finite():
        return None
    figure = number.scaleb(shift).normalize()
    exponent = figure.as_tuple().exponent
    return figure.quantize(Decimal(1)) if isinstance(exponent, int) and exponent > 0 else figure


def _format_percentage(
    value: object, *, ratio_unit: ModeloEditRatioUnit | None, language: OutputLanguage
) -> str | None:
    """Format a ratio as its :func:`percentage_figure`; ``None`` when unreadable."""
    figure = percentage_figure(value, ratio_unit)
    if figure is None:
        return None
    grouped = group_decimal_text(_decimal_text(figure), language, minus=SCREEN_MINUS_SIGN)
    return None if grouped is None else f"{grouped}{_PERCENT_SUFFIX}"


def money_words(amount: Decimal | str, language: OutputLanguage) -> str:
    """Write a served amount as a box writes money in ``language``, keeping its sign."""
    return format_casilla_value(Decimal(amount), data_type="money", language=language)


def amount_in_currency_words(amount: Decimal | str, currency: str, language: OutputLanguage) -> str:
    """Write ``amount`` of ``currency`` in ``language``: euros as a box writes money, others with their code."""
    if currency == DEFAULT_CURRENCY:
        return money_words(amount, language)
    return f"{format_casilla_value(Decimal(amount), data_type='decimal', language=language)} {currency}"


def absent_value_text(language: OutputLanguage) -> str:
    """Return the words that stand in for a value nobody supplied."""
    return _catalogue_text(VALUE_ABSENT_LOCALE_KEY, language)


__all__ = [
    "LOCALE_NUMBER_FORMATS",
    "SCREEN_MINUS_SIGN",
    "VALUE_ABSENT_LOCALE_KEY",
    "VALUE_FALSE_LOCALE_KEY",
    "VALUE_TRUE_LOCALE_KEY",
    "LocaleNumberFormat",
    "UnknownValuePresentationError",
    "ValuePresentationCatalogueError",
    "ValuePresentationKind",
    "absent_value_text",
    "amount_in_currency_words",
    "date_words",
    "format_casilla_value",
    "group_decimal_text",
    "money_words",
    "percentage_figure",
    "value_presentation_kind",
]
