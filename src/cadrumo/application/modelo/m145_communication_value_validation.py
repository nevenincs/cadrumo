"""Registry-defined value shapes and constraints for Modelo 145 communications."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation

from ...core.decimal.coercion import coerce_decimal_strict
from ...core.decimal.grammar import (
    CENT_FRACTION_DIGITS,
    european_thousands_reading_is_ambiguous,
    try_parse_canonical_decimal,
)
from ...core.decimal.request_text import request_decimal_text
from ...core.errors.error_codes import resolve_error_message
from ...core.identity.documents import IdentityError
from ...core.money.rounding import CENT
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.schema_surfaces import CasillaDefinition
from ...domain.calculations.registry.tax_id_runtime import validate_runtime_spanish_tax_id

_FOUR_DIGIT_YEAR_PATTERN = re.compile(r"^\d{4}$")
_ISO_DATE_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
_AEAT_DATE_PATTERN = re.compile(r"^(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])\d{4}$")
M145_COMPLEMENTARY_PAGE_ROLE = "modelo_145_pagina_complementaria"


def _nif_value_shape_issue(value: str, *, authority: GovernedFactSource) -> str | None:
    try:
        validate_runtime_spanish_tax_id(value, authority=authority)
    except IdentityError as exc:
        return resolve_error_message(exc)
    return None


def _year_value_shape_issue(value: str) -> str | None:
    if not _FOUR_DIGIT_YEAR_PATTERN.fullmatch(value):
        return "value must be a four-digit year"
    return None


def _date_value_shape_issue(value: str) -> str | None:
    if not (_ISO_DATE_PATTERN.fullmatch(value) or _AEAT_DATE_PATTERN.fullmatch(value)):
        return "value must be ISO yyyy-mm-dd or AEAT ddmmaaaa"
    return None


def _integer_value_shape_issue(value: str) -> str | None:
    if not value.isdecimal():
        return "value must contain only decimal digits"
    return None


def _money_value_shape_issue(value: str) -> str | None:
    try:
        # DECIMAL-TEXT-RATIONALE-M145-SHAPE-PREDICATE: this judges a record
        # that is already stored, and only the raise is read. The strict
        # grammar is applied where the amount is entered; applied here it would
        # stop a stored communication from being exported or delivered. A
        # stored amount that reads two ways is reported as an advisory.
        coerce_decimal_strict(value)
    except (InvalidOperation, ValueError) as exc:
        return f"value is not a valid decimal amount: {type(exc).__name__}"
    return None


_VALUE_SHAPE_VALIDATORS: Mapping[str, Callable[[str], str | None]] = {
    "year": _year_value_shape_issue,
    "date": _date_value_shape_issue,
    "integer": _integer_value_shape_issue,
    "money": _money_value_shape_issue,
}


def m145_value_shape_issue(casilla: CasillaDefinition, value: str, *, authority: GovernedFactSource) -> str | None:
    """Return the registry field's primitive shape refusal, preserving optional blanks."""
    stripped = value.strip()
    if not stripped:
        # Optional text can carry an explicit blank wire token (DR145 page 2).
        # Required fields and role-specific value constraints are checked separately.
        if casilla.data_type == "text" and not casilla.required:
            return None
        return "value must not be blank"
    if casilla.data_type == "nif":
        return _nif_value_shape_issue(stripped, authority=authority)
    validator = _VALUE_SHAPE_VALIDATORS.get(casilla.data_type)
    return None if validator is None else validator(stripped)


def m145_amount_may_be_entered(casilla: CasillaDefinition, value: str) -> bool:
    """Whether a stated value is blank, no amount, or an amount in euros that reads one way only."""
    if casilla.data_type != "money" or not value.strip():
        return True
    # The export takes the stored characters as they are, so an amount with spaces around it is refused too.
    return (
        value == value.strip()
        and try_parse_canonical_decimal(value, signed=False, max_fraction_digits=CENT_FRACTION_DIGITS) is not None
    )


def m145_two_way_amount(casilla: CasillaDefinition, value: str) -> str | None:
    """Return the amount a stored value is read as when its point could separate thousands, else ``None``."""
    stripped = value.strip()
    if casilla.data_type != "money" or not european_thousands_reading_is_ambiguous(stripped):
        return None
    amount = Decimal(stripped)
    in_cents = amount.quantize(CENT)
    return request_decimal_text(in_cents if in_cents == amount else amount)


def m145_constraint_issue(casilla: CasillaDefinition, value: str) -> str | None:
    """Check the declared text and numeric constraints, preserving the page marker's wire token."""
    if casilla.constraints is None:
        return None
    if casilla.semantic_role == M145_COMPLEMENTARY_PAGE_ROLE and casilla.data_type == "text" and not casilla.required:
        # DR145 v2.0 row 2 is one byte: blanco or "C". The optional marker's
        # enum constrains its present token; an explicit ordinary-page blank
        # has the same meaning as absence. Keep the raw wire token here so
        # tabs, multiple spaces and padded "C" cannot pass and fail at export.
        if value in {"", " "}:
            return None
    else:
        value = value.strip()
    text_issue = casilla.constraints.violates_text(value)
    if text_issue is not None:
        return text_issue
    if casilla.data_type not in {"integer", "money"}:
        return None
    try:
        # DECIMAL-TEXT-RATIONALE-M145-CONSTRAINT-STORED: a stored amount is
        # compared as the export reads it, so a ``1.000`` stored before entry
        # refused it counts as one euro here and in the exported bytes alike,
        # and the record's advisory names it.
        numeric = coerce_decimal_strict(value)
    except (InvalidOperation, ValueError):
        return None
    return casilla.constraints.violates(numeric)
