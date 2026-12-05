"""Say what a verification finding found, with every fact written the way the filer reads it.

A finding carries its catalogue key and typed facts: periods as registry tokens
(``4T``, ``0A``), dates in ISO form, boxes by their registry ids, amounts in
their canonical spelling. Interpolated as they are, those tokens reach the
sentence. This module writes each fact in words before the catalogue sees it: a
period by its name, a date in the language's order, an amount with the
language's marks, a box by its printed number or the words the form gives it.
An identifier the filer has no use for, such as a binding, transaction or
predicate id, is never handed to the sentence at all; it stays in the finding
for technical details.

Every fact a producer supplies has one declared kind in
:data:`FINDING_FACT_KINDS`. A fact whose name is not declared there is treated
as an identifier and left out of the sentence, so a new fact never leaks a
token before someone decides how it reads.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...domain.calculations.registry.modelo_localization import binding_label_text
from ...domain.modelos.verification_report import ModeloVerificationFinding
from ...domain.user_profile.labels import profile_field_label_key
from .value_presentation import amount_in_currency_words, format_casilla_value, money_words

#: What a producer states for a list of periods that is empty.
NO_PERIODS_FACT: Final = "none"
PERIOD_LIST_SEPARATOR: Final = "|"
BOX_LIST_SEPARATOR: Final = ","
#: How a finding stored before each stated carry had its own finding joined the bindings it stated.
BINDING_LIST_SEPARATOR: Final = "|"
PROFILE_FIELD_SEPARATOR: Final = ","


class FindingFactKind(StrEnum):
    """How one finding fact is written into its sentence."""

    #: A filing period's registry token, written as the period's name without its year.
    PERIOD = "period"
    #: Several period tokens joined by ``|``, each written as its name, or :data:`NO_PERIODS_FACT` for none.
    PERIODS = "periods"
    #: A calendar date in ISO form, written in the language's order.
    DATE = "date"
    #: A casilla id, written as its printed box number or the words the form gives it.
    BOX = "box"
    #: Several casilla ids joined by ``,``, each written as its box.
    BOXES = "boxes"
    #: The printed number of the finding's own box, written as the form prints it.
    BOX_NUMBER = "box_number"
    #: A binding of the finding's declaration, written as the box the form fills from it or the label it declares.
    BINDING = "binding"
    #: A modelo number, kept as its three digits.
    MODELO = "modelo"
    #: A tax year, kept as its four digits.
    YEAR = "year"
    #: An amount of euros, written with the language's marks and two places at least.
    MONEY = "money"
    #: An amount of euros the sentence does not name the currency of, written as a box writes money, sign included.
    EUROS = "euros"
    #: Any other figure, written with the language's marks and its own places.
    NUMBER = "number"
    #: A whole count, written with the language's marks.
    COUNT = "count"
    #: An official code the filer reads on AEAT's own forms, such as a country or income type code.
    OFFICIAL_CODE = "official_code"
    #: A number the filer reads printed on one of their own documents, such as an invoice number, kept as written.
    DOCUMENT_NUMBER = "document_number"
    #: An ISO 4217 currency code, written as its code; an amount keyed to it is written in that currency.
    CURRENCY = "currency"
    #: Canonical ``section.field`` profile addresses joined by ``,``, each written as the profile labels it.
    PROFILE_FIELDS = "profile_fields"
    #: An identifier with no meaning to the filer; kept for technical details, never in the sentence.
    TECHNICAL = "technical"


FINDING_FACT_KINDS: Final[Mapping[str, FindingFactKind]] = MappingProxyType(
    {
        # Periods, as registry tokens.
        "period": FindingFactKind.PERIOD,
        "period_code": FindingFactKind.PERIOD,
        "source_period": FindingFactKind.PERIOD,
        "target_period": FindingFactKind.PERIOD,
        # The period whose return now states another figure than the one a carry was taken at.
        "stated_on_period": FindingFactKind.PERIOD,
        "checked_periods": FindingFactKind.PERIODS,
        "unchecked_periods": FindingFactKind.PERIODS,
        # Dates.
        "activity_start_date": FindingFactKind.DATE,
        "transaction_date": FindingFactKind.DATE,
        "invoice_date": FindingFactKind.DATE,
        "cutoff_date": FindingFactKind.DATE,
        # Boxes, by casilla id or printed number.
        "casilla_id": FindingFactKind.BOX,
        "open_casilla_id": FindingFactKind.BOX,
        "box": FindingFactKind.BOX,
        "ingreso_id": FindingFactKind.BOX,
        "reduccion_id": FindingFactKind.BOX,
        "rnt_id": FindingFactKind.BOX,
        "floor_box": FindingFactKind.BOX,
        "contribution_casilla_id": FindingFactKind.BOX,
        "source_box": FindingFactKind.BOX,
        "option_box": FindingFactKind.BOX,
        "acquisition_box": FindingFactKind.BOX,
        "construction_box": FindingFactKind.BOX,
        "boxes": FindingFactKind.BOXES,
        "casilla_number": FindingFactKind.BOX_NUMBER,
        # The carry a stated prior-period figure fills, by the box the form shows it in.
        "stated_binding": FindingFactKind.BINDING,
        # Modelos and years.
        "modelo": FindingFactKind.MODELO,
        "modelo_code": FindingFactKind.MODELO,
        "modelo_id": FindingFactKind.MODELO,
        "source_modelo": FindingFactKind.MODELO,
        "sibling_modelo": FindingFactKind.MODELO,
        "target_modelo": FindingFactKind.MODELO,
        "filing_year": FindingFactKind.YEAR,
        "source_filing_year": FindingFactKind.YEAR,
        "target_filing_year": FindingFactKind.YEAR,
        "authored_filing_year": FindingFactKind.YEAR,
        "prior_filing_year": FindingFactKind.YEAR,
        # Amounts of euros.
        "casilla_value": FindingFactKind.MONEY,
        "computed_value": FindingFactKind.MONEY,
        "current_value_eur": FindingFactKind.MONEY,
        "delta_value_eur": FindingFactKind.MONEY,
        "filed_value": FindingFactKind.MONEY,
        "gap": FindingFactKind.MONEY,
        "ingreso_value": FindingFactKind.MONEY,
        "m303_total": FindingFactKind.MONEY,
        "m349_total": FindingFactKind.MONEY,
        "summary_total": FindingFactKind.MONEY,
        "periodic_total": FindingFactKind.MONEY,
        "prior_value_eur": FindingFactKind.MONEY,
        "printed_sum": FindingFactKind.MONEY,
        "redeclaration_increase_threshold_eur": FindingFactKind.MONEY,
        "reduccion_value": FindingFactKind.MONEY,
        "rnt_value": FindingFactKind.MONEY,
        "sublimit": FindingFactKind.MONEY,
        "total_base": FindingFactKind.MONEY,
        "base_amount": FindingFactKind.MONEY,
        "expected_cuota": FindingFactKind.MONEY,
        "recorded_cuota": FindingFactKind.MONEY,
        "limit": FindingFactKind.MONEY,
        "stated": FindingFactKind.MONEY,
        "held_turnover": FindingFactKind.MONEY,
        "stated_turnover": FindingFactKind.MONEY,
        "pending_total": FindingFactKind.MONEY,
        "capacity": FindingFactKind.MONEY,
        "floor_value": FindingFactKind.MONEY,
        "limited_total": FindingFactKind.MONEY,
        "after_limited": FindingFactKind.MONEY,
        "stored_value": FindingFactKind.MONEY,
        "invoice_sourced_value": FindingFactKind.MONEY,
        "typed_value": FindingFactKind.MONEY,
        "modification_base_value": FindingFactKind.MONEY,
        "recargo_value": FindingFactKind.MONEY,
        # Other figures.
        "declared": FindingFactKind.NUMBER,
        "transaction_amount": FindingFactKind.NUMBER,
        "threshold": FindingFactKind.NUMBER,
        "iva_rate_percent": FindingFactKind.NUMBER,
        "weighted_count": FindingFactKind.NUMBER,
        "percentage": FindingFactKind.NUMBER,
        # A prior-period amount the filer stated; every carry a filer can state is money.
        "value": FindingFactKind.EUROS,
        # The figure that period states now for the same carry, written as the stated one is.
        "current_value": FindingFactKind.EUROS,
        # Counts.
        "own_missing_count": FindingFactKind.COUNT,
        "sibling_missing_count": FindingFactKind.COUNT,
        "changed_count": FindingFactKind.COUNT,
        "added_count": FindingFactKind.COUNT,
        "claims_added": FindingFactKind.COUNT,
        "claims_removed": FindingFactKind.COUNT,
        "contradicting_invoice_count": FindingFactKind.COUNT,
        "contradicting_ledger_row_count": FindingFactKind.COUNT,
        "declared_perceptors": FindingFactKind.COUNT,
        "disposals_changed": FindingFactKind.COUNT,
        "removed_count": FindingFactKind.COUNT,
        "rows_changed": FindingFactKind.COUNT,
        "rows_current": FindingFactKind.COUNT,
        "rows": FindingFactKind.COUNT,
        "rows_recorded": FindingFactKind.COUNT,
        "registered_activity_rows": FindingFactKind.COUNT,
        "schedules_changed": FindingFactKind.COUNT,
        "settled_prior_accrual_rows": FindingFactKind.COUNT,
        "source_issue_count": FindingFactKind.COUNT,
        "source_modelo_count": FindingFactKind.COUNT,
        "source_ref_count": FindingFactKind.COUNT,
        "summary_perceptors": FindingFactKind.COUNT,
        "unidentified_source_count": FindingFactKind.COUNT,
        # Official codes printed on AEAT's forms.
        "country_code": FindingFactKind.OFFICIAL_CODE,
        "transaction_currency": FindingFactKind.OFFICIAL_CODE,
        "tipo_renta_code": FindingFactKind.OFFICIAL_CODE,
        "entered": FindingFactKind.OFFICIAL_CODE,
        "expected": FindingFactKind.OFFICIAL_CODE,
        # Numbers printed on the filer's own documents.
        "invoice_number": FindingFactKind.DOCUMENT_NUMBER,
        # An invoice's total, written in the currency its own fact names.
        "invoice_total": FindingFactKind.MONEY,
        "invoice_currency": FindingFactKind.CURRENCY,
        # Profile details, by the labels the profile shows them under.
        "profile_fields": FindingFactKind.PROFILE_FIELDS,
        # The filer's own sector names in their prorrata register, kept as written.
        "sector_ids": FindingFactKind.DOCUMENT_NUMBER,
        # Identifiers, for technical details only.
        "anchored": FindingFactKind.TECHNICAL,
        "membership_available": FindingFactKind.TECHNICAL,
        "attestation_profile_path": FindingFactKind.TECHNICAL,
        "attested_periods": FindingFactKind.TECHNICAL,
        "binding_id": FindingFactKind.TECHNICAL,
        "profile_path": FindingFactKind.TECHNICAL,
        "reason": FindingFactKind.TECHNICAL,
        "blocker_codes": FindingFactKind.TECHNICAL,
        "condition_id": FindingFactKind.TECHNICAL,
        "declared_grade": FindingFactKind.TECHNICAL,
        "diagnostic_reason_code": FindingFactKind.TECHNICAL,
        "document_id": FindingFactKind.TECHNICAL,
        "error_type": FindingFactKind.TECHNICAL,
        "fact_id": FindingFactKind.TECHNICAL,
        "group_code": FindingFactKind.TECHNICAL,
        "invoice_id": FindingFactKind.TECHNICAL,
        # The earlier declaration a finding opens, served as the line's door and never written.
        "source_work_unit_id": FindingFactKind.TECHNICAL,
        "iva_category_code": FindingFactKind.TECHNICAL,
        "mismatch_kind": FindingFactKind.TECHNICAL,
        "origin_code": FindingFactKind.TECHNICAL,
        "origin_ids": FindingFactKind.TECHNICAL,
        "position_key": FindingFactKind.TECHNICAL,
        "predicate_id": FindingFactKind.TECHNICAL,
        "profile_field_id": FindingFactKind.TECHNICAL,
        "reason_code": FindingFactKind.TECHNICAL,
        "requested_grade": FindingFactKind.TECHNICAL,
        "scenario_id": FindingFactKind.TECHNICAL,
        "source_family": FindingFactKind.TECHNICAL,
        "source_kind_code": FindingFactKind.TECHNICAL,
        "source_modelos": FindingFactKind.TECHNICAL,
        "source_ref": FindingFactKind.TECHNICAL,
        "source_ref_ids": FindingFactKind.TECHNICAL,
        "target_cells": FindingFactKind.TECHNICAL,
        "transaction_id": FindingFactKind.TECHNICAL,
        "transaction_ids": FindingFactKind.TECHNICAL,
        "transaction_count": FindingFactKind.TECHNICAL,
        "required_evidence_authority": FindingFactKind.TECHNICAL,
        "unattested_periods": FindingFactKind.TECHNICAL,
    }
)
"""The one kind of every fact a finding producer supplies, which decides how it is written."""

_EARLIER_FACT_NAMES: Final[Mapping[str, str]] = MappingProxyType({"stated_binding": "binding_id"})
"""A fact a sentence names, keyed to the fact that carried the same value in findings stored before it existed.

A verification report keeps the facts its run produced, so a sentence whose
fact was added later reads that fact from the earlier one rather than show its
placeholder.
"""

_CURRENCY_OF_AMOUNT_FACTS: Final[Mapping[str, str]] = MappingProxyType({"invoice_total": "invoice_currency"})
"""An amount fact keyed to the fact naming its currency, so the amount is written in that currency."""

_PERIOD_LOCALE_KEYS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "1T": "application.modelo.finding_fact.period.quarter_1",
        "2T": "application.modelo.finding_fact.period.quarter_2",
        "3T": "application.modelo.finding_fact.period.quarter_3",
        "4T": "application.modelo.finding_fact.period.quarter_4",
        "EXT-1T": "application.modelo.finding_fact.period.quarter_1",
        "EXT-2T": "application.modelo.finding_fact.period.quarter_2",
        "EXT-3T": "application.modelo.finding_fact.period.quarter_3",
        "EXT-4T": "application.modelo.finding_fact.period.quarter_4",
        "1P": "application.modelo.finding_fact.period.instalment_1",
        "2P": "application.modelo.finding_fact.period.instalment_2",
        "3P": "application.modelo.finding_fact.period.instalment_3",
        "4P": "application.modelo.finding_fact.period.instalment_4",
        "0A": "application.modelo.finding_fact.period.annual",
        "01": "application.modelo.finding_fact.period.month_01",
        "02": "application.modelo.finding_fact.period.month_02",
        "03": "application.modelo.finding_fact.period.month_03",
        "04": "application.modelo.finding_fact.period.month_04",
        "05": "application.modelo.finding_fact.period.month_05",
        "06": "application.modelo.finding_fact.period.month_06",
        "07": "application.modelo.finding_fact.period.month_07",
        "08": "application.modelo.finding_fact.period.month_08",
        "09": "application.modelo.finding_fact.period.month_09",
        "10": "application.modelo.finding_fact.period.month_10",
        "11": "application.modelo.finding_fact.period.month_11",
        "12": "application.modelo.finding_fact.period.month_12",
    }
)
"""The name of each period a registry token stands for; an OSS extended quarter reads as its quarter."""
_OTHER_PERIOD_LOCALE_KEY: Final[str] = "application.modelo.finding_fact.period.other"
_UNKNOWN_DATE_LOCALE_KEY: Final[str] = "application.modelo.finding_fact.date_unknown"
_UNNUMBERED_BOX_LOCALE_KEY: Final[str] = "application.modelo.finding_fact.box_unnumbered"
_UNKNOWN_MODELO_LOCALE_KEY: Final[str] = "application.modelo.finding_fact.modelo_unknown"
_ABSENT_VALUE_LOCALE_KEY: Final[str] = "application.modelo.finding_fact.value_absent"
_BOX_NUMBER_SHAPE: Final = r"\d{1,4}[A-Z]?"
_MODELO_ID_SHAPE: Final = r"\d{3}"
_YEAR_SHAPE: Final = r"\d{4}"
_BOX_NUMBER: Final[re.Pattern[str]] = re.compile(_BOX_NUMBER_SHAPE)
_MODELO_NUMBER: Final[re.Pattern[str]] = re.compile(_MODELO_ID_SHAPE)
_YEAR: Final[re.Pattern[str]] = re.compile(_YEAR_SHAPE)
_MONEY_PLACES: Final[Decimal] = Decimal("0.01")
_MONEY_EXPONENT: Final = -2

type FindingFactValue = str | int | bool | Decimal


def _figure(value: FindingFactValue) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        figure = Decimal(value)
    except InvalidOperation:
        return None
    return figure if figure.is_finite() else None


def _in_words(key: str, language: OutputLanguage) -> str:
    return tr(key, locale=language.value)


def period_name_words(code: str, language: OutputLanguage) -> str:
    """Name the period a registry token stands for in words ("anual", "1.er trimestre", "marzo"), never as the token."""
    return _in_words(_PERIOD_LOCALE_KEYS.get(code, _OTHER_PERIOD_LOCALE_KEY), language)


def _period(value: FindingFactValue, language: OutputLanguage) -> str:
    return period_name_words(str(value), language)


def _periods(value: FindingFactValue, language: OutputLanguage) -> str:
    text = str(value)
    if text == NO_PERIODS_FACT:
        return _in_words(_ABSENT_VALUE_LOCALE_KEY, language)
    return ", ".join(_period(token, language) for token in text.split(PERIOD_LIST_SEPARATOR))


def _date(value: FindingFactValue, language: OutputLanguage) -> str:
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return _in_words(_UNKNOWN_DATE_LOCALE_KEY, language)
    return format_casilla_value(day, data_type="date", language=language)


def _box(value: FindingFactValue, box_words: Mapping[str, str], language: OutputLanguage) -> str:
    text = str(value)
    words = box_words.get(text)
    if words is not None and words:
        return words
    if _BOX_NUMBER.fullmatch(text):
        return text
    return _in_words(_UNNUMBERED_BOX_LOCALE_KEY, language)


def _binding(
    value: FindingFactValue, box_words: Mapping[str, str], modelo: str | None, language: OutputLanguage
) -> str:
    """The box the form fills from a binding, else the words it shows it with or its label, never its identifier.

    The result is a whole phrase the sentence names it by: a numbered box as
    that box, words as a quoted name, so no sentence puts a name where a box
    number goes. Several bindings joined by ``|`` are each written so, in turn.
    """
    if BINDING_LIST_SEPARATOR in str(value):
        return ", ".join(
            dict.fromkeys(
                _binding(token, box_words, modelo, language) for token in str(value).split(BINDING_LIST_SEPARATOR)
            )
        )
    text = str(value)
    words = box_words.get(text)
    if words is not None and words:
        return _box_phrase(words, language) if _BOX_NUMBER.fullmatch(words) else _named_phrase(words, language)
    if modelo is not None:
        label = binding_label_text(modelo, text, locale=language.value)
        if label != text:
            return _named_phrase(label, language)
    return _box_phrase(_in_words(_UNNUMBERED_BOX_LOCALE_KEY, language), language)


def _box_phrase(box: str, language: OutputLanguage) -> str:
    return tr("application.modelo.finding_fact.binding_box", locale=language.value, box=box)


def _named_phrase(words: str, language: OutputLanguage) -> str:
    return tr("application.modelo.finding_fact.binding_named", locale=language.value, label=words)


def _boxes(value: FindingFactValue, box_words: Mapping[str, str], language: OutputLanguage) -> str:
    return ", ".join(_box(token, box_words, language) for token in str(value).split(BOX_LIST_SEPARATOR))


def _figure_text(value: FindingFactValue, kind: FindingFactKind, language: OutputLanguage) -> str:
    figure = _figure(value)
    if figure is None:
        return _in_words(_ABSENT_VALUE_LOCALE_KEY, language)
    exponent = figure.as_tuple().exponent
    if kind is FindingFactKind.MONEY and isinstance(exponent, int) and exponent > _MONEY_EXPONENT:
        figure = figure.quantize(_MONEY_PLACES)
    data_type = "integer" if kind is FindingFactKind.COUNT else "decimal"
    return format_casilla_value(figure, data_type=data_type, language=language)


def _plain(value: FindingFactValue, pattern: re.Pattern[str], fallback_key: str, language: OutputLanguage) -> str:
    text = str(value)
    return text if pattern.fullmatch(text) else _in_words(fallback_key, language)


def _modelo_number(value: FindingFactValue, language: OutputLanguage) -> str:
    return _plain(value, _MODELO_NUMBER, _UNKNOWN_MODELO_LOCALE_KEY, language)


def _year(value: FindingFactValue, language: OutputLanguage) -> str:
    return _plain(value, _YEAR, _ABSENT_VALUE_LOCALE_KEY, language)


def _profile_fields(value: FindingFactValue, language: OutputLanguage) -> str:
    labels: list[str] = []
    for path in str(value).split(PROFILE_FIELD_SEPARATOR):
        section_key, _, field_key = path.partition(".")
        labels.append(_in_words(profile_field_label_key(section_key, field_key), language))
    return ", ".join(labels)


def _euros(value: FindingFactValue, language: OutputLanguage) -> str:
    figure = _figure(value)
    if figure is None:
        return _in_words(_ABSENT_VALUE_LOCALE_KEY, language)
    return money_words(figure, language)


def _official_code(value: FindingFactValue, language: OutputLanguage) -> str:
    return str(value)


def _document_number(value: FindingFactValue, language: OutputLanguage) -> str:
    return str(value)


# The kinds written from their value and the output language alone; the box kinds
# also read the form's box words, and every remaining kind is a figure.
_VALUE_WRITERS: Final[Mapping[FindingFactKind, Callable[[FindingFactValue, OutputLanguage], str]]] = MappingProxyType(
    {
        FindingFactKind.PERIOD: _period,
        FindingFactKind.PERIODS: _periods,
        FindingFactKind.DATE: _date,
        FindingFactKind.MODELO: _modelo_number,
        FindingFactKind.YEAR: _year,
        FindingFactKind.OFFICIAL_CODE: _official_code,
        FindingFactKind.DOCUMENT_NUMBER: _document_number,
        FindingFactKind.CURRENCY: _official_code,
        FindingFactKind.PROFILE_FIELDS: _profile_fields,
        FindingFactKind.EUROS: _euros,
    }
)


def fact_text(
    kind: FindingFactKind,
    value: FindingFactValue,
    language: OutputLanguage,
    *,
    box_words: Mapping[str, str],
    own_box: str | None = None,
    modelo: str | None = None,
) -> str | None:
    """Write one fact of ``kind`` the way the filer reads it, or ``None`` for an identifier.

    ``box_words`` names a box by its casilla id, as the form shows it: its
    printed number, or the words the form gives a box that has none; it names
    the box a binding fills by the binding's id the same way. ``own_box`` is
    those words for the finding's own casilla, which a printed number fact
    prefers. ``modelo`` is the declaration whose binding labels a binding fact
    falls back to.
    """
    if kind is FindingFactKind.TECHNICAL:
        return None
    if kind is FindingFactKind.BOX:
        return _box(value, box_words, language)
    if kind is FindingFactKind.BOXES:
        return _boxes(value, box_words, language)
    if kind is FindingFactKind.BOX_NUMBER:
        return own_box or _box(value, {}, language)
    if kind is FindingFactKind.BINDING:
        return _binding(value, box_words, modelo, language)
    writer = _VALUE_WRITERS.get(kind)
    return writer(value, language) if writer is not None else _figure_text(value, kind, language)


BELOW_FILING_GRADE_NOTICE_LOCALE_KEY: Final = "application.modelo.findings.checked_below_filing_grade"
"""Says a check ran against an edition below filing grade, served after the finding's own sentence."""


def with_below_filing_grade_notice(message: str, finding: ModeloVerificationFinding, *, locale: str | None) -> str:
    """Serve ``message`` followed by the below-filing-grade notice when the finding was checked below it.

    A finding checked at filing grade keeps its sentence unchanged. ``locale``
    ``None`` renders in the configured output language.
    """
    if finding.below_filing_grade is None:
        return message
    return f"{message} {tr(BELOW_FILING_GRADE_NOTICE_LOCALE_KEY, locale=locale)}"


def finding_message_text(
    finding: ModeloVerificationFinding,
    language: OutputLanguage,
    *,
    box_words: Mapping[str, str] | None = None,
) -> str:
    """Render the finding's own sentence in ``language`` with each fact written in words.

    ``box_words`` names boxes by casilla id as the form shows them; a box it
    does not name reads as its printed number when its id is one, and
    otherwise as a box without a number, never as its id. A finding checked
    against an edition below filing grade is followed by the words that say so.
    """
    words = box_words or {}
    own_box = None if finding.casilla_id is None else words.get(finding.casilla_id)
    target_modelo = finding.message_facts.get("target_modelo")
    modelo = None if target_modelo is None else str(target_modelo)
    stated = dict(finding.message_facts)
    for name, earlier in _EARLIER_FACT_NAMES.items():
        if name not in stated and earlier in stated:
            stated[name] = stated[earlier]
    facts: dict[str, str] = {}
    for name, value in stated.items():
        currency = stated.get(_CURRENCY_OF_AMOUNT_FACTS.get(name, ""))
        amount = None if currency is None else _figure(value)
        if currency is not None and amount is not None:
            facts[name] = amount_in_currency_words(amount, str(currency), language)
            continue
        text = fact_text(
            FINDING_FACT_KINDS.get(name, FindingFactKind.TECHNICAL),
            value,
            language,
            box_words=words,
            own_box=own_box,
            modelo=modelo,
        )
        if text is not None:
            facts[name] = text
    return with_below_filing_grade_notice(
        tr(finding.message_locale_key, locale=language.value, **facts), finding, locale=language.value
    )


__all__ = [
    "BELOW_FILING_GRADE_NOTICE_LOCALE_KEY",
    "BINDING_LIST_SEPARATOR",
    "BOX_LIST_SEPARATOR",
    "FINDING_FACT_KINDS",
    "NO_PERIODS_FACT",
    "PERIOD_LIST_SEPARATOR",
    "PROFILE_FIELD_SEPARATOR",
    "FindingFactKind",
    "fact_text",
    "finding_message_text",
    "period_name_words",
    "with_below_filing_grade_notice",
]
