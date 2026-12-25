"""Lossless decimal facts with identical input and output wire schemas."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Final, Self, cast, overload

from pydantic import BaseModel, Field, model_validator

from ...core.decimal.request_text import ThousandsReadingError, request_decimal_text, require_request_decimal
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG

#: The texts ``str(Decimal(x))`` writes for a finite value: sign, digits, fraction and exponent.
PUBLIC_DECIMAL_PATTERN: Final = r"^-?\d+(\.\d+)?(E[+-]\d+)?$"


class PublicDecimal(BaseModel):
    """An explicit decimal discriminator preserves a fact's scalar type."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    decimal: str = Field(
        pattern=PUBLIC_DECIMAL_PATTERN,
        description=(
            "Decimal text: an optional '-', digits and an optional '.' with fraction digits, such as '825.62' "
            "or '0.25'; no thousands separator, comma, '+' or spaces. The text is kept as written."
        ),
    )

    @model_validator(mode="after")
    def _canonical_decimal(self) -> Self:
        try:
            parsed = Decimal(self.decimal)
        except InvalidOperation:
            raise ValueError("invalid decimal fact") from None
        if not parsed.is_finite() or str(parsed) != self.decimal:
            raise ValueError("decimal fact must be finite and canonical")
        return self


def require_stated_decimal[ValueT](value: ValueT) -> ValueT:
    """Hold a decimal a person or a model states in a request to the one grammar of request decimal text.

    A request model runs it after every field, ``field_validator("*")``, so a
    decimal field added later is judged too; any other value passes unchanged.
    ``84.500`` is refused, since its point may separate thousands, and the text
    stays as written. A nested value is judged by its own model: one that a
    request only hands back from an earlier read declares no such validator.
    """
    if isinstance(value, PublicDecimal):
        require_request_decimal(value.decimal, field_name="decimal")
    return value


def require_stated_decimals[ValueT](value: ValueT) -> ValueT:
    """Hold every decimal inside a stated nested value to the same grammar.

    For a snapshot that reads also serve: the read serves what is recorded, and
    only the request that states the snapshot is judged.
    """
    _require_nested(value, ())
    return value


def _require_nested(value: object, path: tuple[str | int, ...]) -> None:
    if isinstance(value, PublicDecimal | Decimal):
        try:
            require_request_decimal(str(value) if isinstance(value, Decimal) else value.decimal, field_name="decimal")
        except ThousandsReadingError as error:
            raise ThousandsReadingError(
                str(error), takes_three_decimals=error.takes_three_decimals, path=path
            ) from error
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            _require_nested(getattr(value, name), (*path, name))
    elif isinstance(value, tuple):
        for index, item in enumerate(cast("tuple[object, ...]", value)):
            _require_nested(item, (*path, index))


def stated_decimal(value: Decimal) -> PublicDecimal:
    """Write a known number so that a request takes it back: ``1.234`` becomes ``1.2340``."""
    return PublicDecimal(decimal=request_decimal_text(value))


type PublicScalar = str | int | bool | PublicDecimal


class PublicNamedScalar(BaseModel):
    """One named fact in an immutable, duplicate-free collection."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    key: str
    value: PublicScalar


def project_facts(values: Mapping[str, str | int | bool | Decimal]) -> tuple[PublicNamedScalar, ...]:
    """Give unordered facts a deterministic transport order."""
    return tuple(PublicNamedScalar(key=key, value=project_scalar(value)) for key, value in sorted(values.items()))


def restore_facts(values: tuple[PublicNamedScalar, ...]) -> dict[str, str | int | bool | Decimal]:
    """Refuse duplicate names rather than silently dropping a fact."""
    if len({item.key for item in values}) != len(values):
        raise ValueError("duplicate public fact name")
    return {item.key: restore_scalar(item.value) for item in values}


@overload
def project_scalar(value: Decimal) -> PublicDecimal: ...


@overload
def project_scalar(value: str | int | bool | Decimal) -> PublicScalar: ...


def project_scalar(value: str | int | bool | Decimal) -> PublicScalar:
    """Preserve strings, booleans and integers; explicitly tag decimal facts."""
    return PublicDecimal(decimal=str(value)) if isinstance(value, Decimal) else value


def restore_scalar(value: PublicScalar) -> str | int | bool | Decimal:
    """Restore only the decimal variant to its canonical arithmetic value."""
    return Decimal(value.decimal) if isinstance(value, PublicDecimal) else value
