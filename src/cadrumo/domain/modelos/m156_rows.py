"""Typed member facts for the Modelo 156 annual contribution record.

AEAT's type-2 design declares twelve independent monthly S/N indicators and
contribution amounts. Missing facts remain missing; N does not imply zero.
These records do not by themselves enroll a filing or editor capability.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_CONFIG
from ..calculations.registry.form_codes import require_form_fit_for, require_form_width_for
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource


class Modelo156MonthlyContribution(BaseModel):
    """One explicitly addressed calendar month, with independent source facts."""

    model_config = STRICT_FROZEN_CONFIG

    month: int = Field(ge=1, le=12)
    status: Literal["S", "N"] | None = None
    amount: Decimal | None = Field(default=None, ge=Decimal("0"), allow_inf_nan=False)


class Modelo156AfiliadoRow(BaseModel):
    """One affiliate; membership number remains text to retain leading zeros."""

    model_config = STRICT_FROZEN_CONFIG

    row_type: Literal["afiliado"] = "afiliado"
    nif: str = Field(min_length=1, max_length=64)
    nombre: str | None = Field(default=None, min_length=1, max_length=256)
    numero_afiliacion: str = Field(pattern=r"^[0-9]+$", max_length=64)
    cotizaciones: tuple[Modelo156MonthlyContribution, ...]

    @field_validator("cotizaciones")
    @classmethod
    @pydantic_validation_boundary
    def _complete_calendar(
        cls, values: tuple[Modelo156MonthlyContribution, ...]
    ) -> tuple[Modelo156MonthlyContribution, ...]:
        if {value.month for value in values} != set(range(1, 13)):
            raise ValueError("monthly contributions must name each calendar month exactly once")
        return tuple(sorted(values, key=lambda value: value.month))

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate form-design field widths and lengths against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo156AfiliadoRow.validate_governed_facts")
        require_form_fit_for(self.nif, "m156.nif_max", authority=selected)
        require_form_fit_for(self.nombre, "m156.nombre_max", authority=selected)
        require_form_width_for(self.numero_afiliacion, "m156.numero_afiliacion_digits", authority=selected)
        return self


def create_modelo156_afiliado_row(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> Modelo156AfiliadoRow:
    """Construct and validate one :class:`Modelo156AfiliadoRow` against ``authority``."""
    return load_governed_model(Modelo156AfiliadoRow, fields, authority=authority)


def load_modelo156_afiliado_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Modelo156AfiliadoRow:
    """Validate serialized ``data`` into a :class:`Modelo156AfiliadoRow` under ``authority``."""
    return load_governed_model(Modelo156AfiliadoRow, data, authority=authority, strict=strict)


def validate_modelo156_afiliado_row(
    row: Modelo156AfiliadoRow,
    *,
    authority: GovernedFactSource,
) -> Modelo156AfiliadoRow:
    """Validate an existing :class:`Modelo156AfiliadoRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


__all__ = [
    "Modelo156AfiliadoRow",
    "Modelo156MonthlyContribution",
    "create_modelo156_afiliado_row",
    "load_modelo156_afiliado_row",
    "validate_modelo156_afiliado_row",
]
