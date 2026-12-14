"""Where a taxpayer is tax-resident, and how that has changed.

These models and the region parser were defined directly in the package
namespace, which is why deleting an export map could not make it inert.
They live in a module of their own now.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.parsing.dates import parse_iso8601_date
from ...core.text_fold import fold_diacritics
from ..calculations.registry.ccaa_catalogue import resolve_ccaa_catalogue
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import require_governed_fact_authority
from .ccaa import CCAA
from .constants import SUPPORTED_PROFILE_SCHEMA_VERSION, ProfileSchemaVersion
from .errors import ForalRegimeError, TaxResidenceProfileError

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource


class ResidenceChange(BaseModel, frozen=True, strict=True):
    """One historic tax-residence transition."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    from_ccaa: CCAA | None
    to_ccaa: CCAA
    effective_from: date
    reason: str | None = None

    @field_validator("effective_from", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_effective_from(cls, value: object) -> object:
        if isinstance(value, str):
            return parse_iso8601_date(value)
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate and canonicalize CCAA tokens against ``authority``."""
        selected = require_explicit_authority(authority, subject="CCAA catalogue")
        canonical_from = (
            parse_tax_region(str(self.from_ccaa), authority=selected) if self.from_ccaa is not None else None
        )
        canonical_to = parse_tax_region(str(self.to_ccaa), authority=selected)
        if canonical_from == self.from_ccaa and canonical_to == self.to_ccaa:
            return self
        return self.model_copy(update={"from_ccaa": canonical_from, "to_ccaa": canonical_to})


class TaxResidenceProfile(BaseModel, frozen=True, strict=True):
    """The operator's current ordinary CCAA tax residence for RENTA."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    schema_version: ProfileSchemaVersion = Field(default=SUPPORTED_PROFILE_SCHEMA_VERSION)
    ccaa: CCAA
    tax_residence_since: date | None = None
    tax_residence_change_history: tuple[ResidenceChange, ...] = ()

    @field_validator("tax_residence_change_history", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_change_history(cls, value: object) -> object:
        if isinstance(value, list):
            # CAST-RATIONALE-TAX-RESIDENCE-CHANGE-HISTORY: isinstance narrows to
            # list but not its element type; pydantic re-validates each element
            # against the field's declared item type after this coercion.
            # nosemgrep: no-cast-in-domain-application
            return tuple(cast(list[object], value))
        return value

    @field_validator("tax_residence_since", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_since(cls, value: object) -> object:
        if isinstance(value, str):
            return parse_iso8601_date(value)
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate and canonicalize ``ccaa`` against ``authority``."""
        selected = require_explicit_authority(authority, subject="CCAA catalogue")
        canonical = parse_tax_region(str(self.ccaa), authority=selected)
        if canonical == self.ccaa:
            return self
        return self.model_copy(update={"ccaa": canonical})


def validate_residence_change(
    change: ResidenceChange,
    *,
    authority: GovernedFactSource,
) -> ResidenceChange:
    """Validate a :class:`ResidenceChange` against ``authority``."""
    return validate_governed_model(change, authority=authority)


def create_residence_change(*, authority: GovernedFactSource, **fields: object) -> ResidenceChange:
    """Construct and govern-validate a :class:`ResidenceChange`."""
    return load_governed_model(ResidenceChange, fields, authority=authority)


def validate_tax_residence_profile(
    profile: TaxResidenceProfile,
    *,
    authority: GovernedFactSource,
) -> TaxResidenceProfile:
    """Validate a :class:`TaxResidenceProfile` against ``authority``."""
    return validate_governed_model(profile, authority=authority)


def create_tax_residence_profile(*, authority: GovernedFactSource, **fields: object) -> TaxResidenceProfile:
    """Construct and govern-validate a :class:`TaxResidenceProfile`."""
    return load_governed_model(TaxResidenceProfile, fields, authority=authority)


def load_tax_residence_profile(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> TaxResidenceProfile:
    """Decode and govern-validate a :class:`TaxResidenceProfile` from raw data."""
    return load_governed_model(TaxResidenceProfile, data, authority=authority, strict=strict)


def load_tax_residence_profile_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> TaxResidenceProfile:
    """Decode and govern-validate a :class:`TaxResidenceProfile` from JSON."""
    return load_governed_model_json(TaxResidenceProfile, payload, authority=authority, strict=strict)


def parse_tax_region(raw: str, *, authority: GovernedFactSource | None = None) -> CCAA:
    """Parse a CLI/user tax-region token through the dated CCAA catalogue."""
    normalized = _normalize_region_token(raw)
    selected = require_governed_fact_authority(authority, subject="CCAA catalogue")
    catalogue = resolve_ccaa_catalogue(authority=selected)
    if catalogue.is_foral_alias(normalized):
        raise ForalRegimeError(raw)
    try:
        return catalogue.require(normalized)
    except RegistryValidationError as exc:
        valid = ", ".join(sorted(str(ccaa) for ccaa in catalogue.choices))
        raise TaxResidenceProfileError(
            f"unknown tax-region {raw!r}; valid CCAA values: {valid}",
            context={"tax_region": raw},
        ) from exc


class ResidenceTerritory(StrEnum):
    """What a recorded tax-residence reading establishes about the taxpayer's territory."""

    COMMON = "common"
    FORAL = "foral"
    UNRESOLVED = "unresolved"
    PERIOD_UNKNOWN = "period_unknown"
    """A residence is recorded, but no recorded fact is in force on the date asked about."""


def classify_tax_region(raw: str | None, *, authority: GovernedFactSource | None = None) -> ResidenceTerritory:
    """Classify a recorded tax-region token as common, foral or unresolved.

    An absent reading is common: nothing was recorded that could place the
    taxpayer elsewhere. A reading the catalogue cannot parse is unresolved,
    never common, because it was recorded and still established nothing.
    """
    if raw is None:
        return ResidenceTerritory.COMMON
    try:
        parse_tax_region(raw, authority=authority)
    except ForalRegimeError:
        return ResidenceTerritory.FORAL
    except TaxResidenceProfileError:
        return ResidenceTerritory.UNRESOLVED
    return ResidenceTerritory.COMMON


def _normalize_region_token(raw: str) -> str:
    stripped = raw.strip().casefold().replace(" ", "_").replace("-", "_")
    return fold_diacritics(stripped)
