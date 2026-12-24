"""Request decimal text: any conforming spelling in, one canonical display form out.

A request field that carries a hand-typed decimal as text takes any conforming
spelling (``0.0``, ``2695.5``, ``2695.50``) and holds its canonical display form
(``0``, ``2695.5``, ``2695.5``), so a client never has to learn which spelling a
field wants. The grammar stays :func:`~.grammar.try_parse_canonical_decimal`'s:
no thousands grouping, no comma, no exponent, no sign other than ``-``, and an
ambiguous Spanish thousands reading such as ``1.000`` is refused.

An operation request model may not carry a before-validator or a custom schema
hook, so the field type states the shape (:data:`RequestDecimalText`, whose
``pattern`` reaches the JSON schema) and the field's ``after`` validator calls
:func:`canonical_request_decimal` for the sign, fraction and wording rules and the
canonical form. Each field passes its own refusal wording, so existing messages
stay put; ``{field}`` in a template names the field being validated.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Final

from pydantic import Field

from ..unit_proportion import is_unit_proportion
from .formatting import format_decimal
from .grammar import DECIMAL_TEXT_MAX_LENGTH, european_thousands_reading_is_ambiguous, try_parse_canonical_decimal

DECIMAL_TEXT_PATTERN: Final = r"^-?\d+(\.\d+)?$"
"""The JSON-schema pattern of request decimal text; a field that refuses a sign enforces it in its validator."""

RequestDecimalText = Annotated[
    str, Field(min_length=1, max_length=DECIMAL_TEXT_MAX_LENGTH, pattern=DECIMAL_TEXT_PATTERN)
]
"""The type of a request field holding decimal text."""

_FIELD_PLACEHOLDER: Final = "{field}"
_THOUSANDS_GROUP_DIGITS: Final = 3


class ThousandsReadingError(ValueError):
    """Decimal text whose point may equally separate thousands, such as ``84.500``.

    It carries the field's own wording like every other refusal here, and is a
    type of its own so a caller that speaks the request's language can say why.

    Attributes:
        takes_three_decimals: Whether the field reads three decimals written with
            a zero after them, such as ``1.2340``; a euro-cent field does not.
        path: Where the number is below the value that was validated, when one
            check covered a whole nested value; empty otherwise.
    """

    def __init__(self, wording: str, *, takes_three_decimals: bool = False, path: tuple[str | int, ...] = ()) -> None:
        """Keep the field's wording, what else the field reads, and where the number is."""
        super().__init__(wording)
        self.takes_three_decimals = takes_three_decimals
        self.path = path


_DEFAULT_REFUSAL: Final = "{field} must use canonical decimal text"


def canonical_request_decimal(
    value: str,
    *,
    field_name: str,
    signed: bool,
    max_fraction_digits: int | None = None,
    refusal: str = _DEFAULT_REFUSAL,
    negative_refusal: str | None = None,
    fraction_refusal: str | None = None,
) -> str:
    """Return the canonical display form of conforming decimal text, or refuse it.

    Args:
        value: The text the request carried.
        field_name: The field being validated, named in the refusal wording.
        signed: Whether a leading ``-`` conforms.
        max_fraction_digits: The most fraction digits accepted; ``None`` takes any number.
        refusal: The refusal wording for text that does not conform; ``{field}`` names the field.
        negative_refusal: When given, the wording for a negative value on an unsigned field
            that would otherwise conform; ``{field}`` names the field.
        fraction_refusal: When given, the wording for a number that conforms but for carrying
            more than ``max_fraction_digits`` fraction digits, or that reads as a Spanish
            thousands group such as ``1.000``; ``{field}`` names the field.

    Returns:
        The value in its canonical display form, with no trailing fraction zeros but the one
        that keeps three decimals from reading as thousands: ``1.2340`` stays ``1.2340``.

    Raises:
        ThousandsReadingError: With the field's own wording when the point may separate thousands.
        ValueError: With the field's own wording when the text does not conform otherwise.
    """
    parsed = try_parse_canonical_decimal(value, signed=signed, max_fraction_digits=max_fraction_digits)
    if parsed is None:
        ambiguous = european_thousands_reading_is_ambiguous(value)
        if negative_refusal is not None and not signed:
            negative = try_parse_canonical_decimal(value, signed=True, max_fraction_digits=max_fraction_digits)
            if negative is not None and negative < 0:
                raise ValueError(negative_refusal.replace(_FIELD_PLACEHOLDER, field_name))
        if fraction_refusal is not None and max_fraction_digits is not None:
            uncapped = try_parse_canonical_decimal(value, signed=True, max_fraction_digits=None)
            if ambiguous or uncapped is not None:
                refusal = fraction_refusal
        wording = refusal.replace(_FIELD_PLACEHOLDER, field_name)
        if ambiguous:
            raise ThousandsReadingError(
                wording,
                takes_three_decimals=max_fraction_digits is None or max_fraction_digits > _THOUSANDS_GROUP_DIGITS,
            )
        raise ValueError(wording)
    return _settled(format_decimal(parsed, normalize=True))


def require_request_decimal(value: str, *, field_name: str) -> str:
    """Return conforming decimal text exactly as it was written, or refuse it.

    For a field whose contract keeps the characters: the same grammar and the
    same refusals as :func:`canonical_request_decimal`, without its rewriting.

    Raises:
        ThousandsReadingError: When the point may separate thousands.
        ValueError: When the text does not conform otherwise.
    """
    canonical_request_decimal(value, field_name=field_name, signed=True)
    return value


def request_decimal_text(value: Decimal) -> str:
    """Write a known number as request text that reads one way only.

    The digits are kept, trailing zeros included. A number whose text could be a
    thousands group, such as ``1.234``, takes one more zero.
    """
    return _settled(format_decimal(value))


def _settled(text: str) -> str:
    """Return the text of a known number, with one more zero when its point could separate thousands."""
    return f"{text}0" if european_thousands_reading_is_ambiguous(text) else text


def canonical_request_share(value: str, *, field_name: str, refusal: str) -> str:
    """Return the canonical display form of a share of one, or refuse text that states none.

    A share keeps the fraction digits it has; ``refusal`` is said for text that is
    not a number and for a number outside zero to one alike.
    """
    canonical = canonical_request_decimal(value, field_name=field_name, signed=False, refusal=refusal)
    if not is_unit_proportion(Decimal(canonical)):
        raise ValueError(refusal.replace(_FIELD_PLACEHOLDER, field_name))
    return canonical
