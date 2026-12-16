"""Typed business-premises lease facts captured on an issued invoice."""

from __future__ import annotations

from collections.abc import Callable
from typing import Self, override

from pydantic import (
    BaseModel,
    Field,
    SerializationInfo,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ..calculations.registry.form_codes import RegistryCodedEnum, resolve_form_codes
from ..calculations.registry.governed_fact_boundary import (
    authority_context,
    authority_from_context,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from .errors import InvoiceValidationError
from .rule_findings import InvoiceRuleFinding, InvoiceRuleFindingCode, raise_first_rule_finding

_FORM_ROW_CODES_FACT = "form-row-codes"
_REFERENCE_WIDTH_KEY = "m347.inmueble.referencia_catastral_max"


class SituacionInmueble(RegistryCodedEnum):
    """Where the leased premises are, which the Modelo 347 situation code states."""

    SPAIN_OTHER_THAN_BASQUE_NAVARRE = "spain_other_than_basque_navarre"
    BASQUE_COUNTRY_OR_NAVARRE = "basque_country_or_navarre"
    SPAIN_WITHOUT_CATASTRAL_REFERENCE = "spain_without_catastral_reference"
    ABROAD = "abroad"

    @classmethod
    @override
    def _form_code_source(cls) -> tuple[str, str]:
        return "modelo-347-premises-form-codes", "situacion_inmueble"


SITUACIONES_CON_REFERENCIA_CATASTRAL = frozenset(
    {SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE, SituacionInmueble.BASQUE_COUNTRY_OR_NAVARRE}
)


_SITUACION_BY_VALUE: dict[str, SituacionInmueble] = {member.value: member for member in SituacionInmueble}


def _situacion_inmueble_structural(value: object) -> SituacionInmueble | str:
    """Return a declared member, or the cleaned text that only a form-code lookup can still resolve."""
    if isinstance(value, SituacionInmueble):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        return _SITUACION_BY_VALUE.get(cleaned, cleaned)
    raise InvoiceValidationError("situacion_inmueble must be a declared Modelo 347 situation")


def require_situacion_inmueble(value: object, *, authority: GovernedFactSource) -> SituacionInmueble:
    """Normalize one declared situation, resolving a Modelo 347 form code through ``authority``."""
    structural = _situacion_inmueble_structural(value)
    if isinstance(structural, SituacionInmueble):
        return structural
    try:
        return SituacionInmueble.from_code(structural, authority=authority)
    except ValueError as exc:
        raise InvoiceValidationError("situacion_inmueble must be a declared Modelo 347 situation") from exc


def lease_reference_situation_finding(
    situacion_inmueble: SituacionInmueble | None,
    referencia_catastral: str | None,
) -> InvoiceRuleFinding | None:
    """A situation the Modelo 347 design states as having no cadastral reference carries none."""
    if referencia_catastral is not None and situacion_inmueble in {
        SituacionInmueble.SPAIN_WITHOUT_CATASTRAL_REFERENCE,
        SituacionInmueble.ABROAD,
    }:
        return InvoiceRuleFinding(
            InvoiceRuleFindingCode.LEASE_REFERENCE_NOT_ALLOWED,
            "a situation without a cadastral reference cannot carry one",
            ("referencia_catastral", "situacion_inmueble"),
        )
    return None


def lease_reference_fit_finding(
    referencia_catastral: str | None,
    *,
    authority: GovernedFactSource,
) -> InvoiceRuleFinding | None:
    """A cadastral reference fits the width the Modelo 347 design gives it, read from ``authority``."""
    selected = require_explicit_authority(authority, subject="lease reference width")
    if referencia_catastral is None:
        return None
    limit = resolve_form_codes(_FORM_ROW_CODES_FACT, authority=selected).integer(_REFERENCE_WIDTH_KEY)
    if len(referencia_catastral) <= limit:
        return None
    return InvoiceRuleFinding(
        InvoiceRuleFindingCode.LEASE_REFERENCE_TOO_LONG,
        "a value is longer than the form declares for the cadastral reference",
        ("referencia_catastral",),
        values={"limit": str(limit)},
    )


class BusinessPremisesLease(BaseModel):
    """The lessor's captured lease facts; missing premises detail stays explicit."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    situacion_inmueble: SituacionInmueble | None = None
    referencia_catastral: str | None = Field(default=None, max_length=64)

    @field_validator("situacion_inmueble", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _normalize_situation(cls, value: object, info: ValidationInfo) -> object:
        if value is None:
            return None
        authority = authority_from_context(info.context)
        if authority is not None:
            return require_situacion_inmueble(value, authority=authority)
        structural = _situacion_inmueble_structural(value)
        if isinstance(structural, SituacionInmueble):
            return structural
        raise InvoiceValidationError("situacion_inmueble must be a declared Modelo 347 situation")

    @field_serializer("situacion_inmueble", when_used="json")
    def _serialize_situation(self, value: SituacionInmueble | None, info: SerializationInfo) -> str | None:
        if value is None:
            return None
        authority = require_governed_fact_authority(
            authority_from_context(info.context), subject="BusinessPremisesLease.situacion_inmueble"
        )
        return value.code_for(authority)

    @field_validator("referencia_catastral", mode="before")
    @classmethod
    def _normalize_reference(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return value.strip().upper() or None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_reference_situation(self) -> BusinessPremisesLease:
        raise_first_rule_finding(
            (lease_reference_situation_finding(self.situacion_inmueble, self.referencia_catastral),)
        )
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate the cadastral reference width against ``authority``."""
        selected = require_explicit_authority(authority, subject="BusinessPremisesLease")
        finding = lease_reference_fit_finding(self.referencia_catastral, authority=selected)
        if finding is not None:
            raise CoreValidationError(f"{finding.message} ({_REFERENCE_WIDTH_KEY})")
        return self


def create_business_premises_lease(
    *,
    authority: GovernedFactSource,
    situacion_inmueble: object = None,
    referencia_catastral: object = None,
) -> BusinessPremisesLease:
    """Construct and govern-validate one :class:`BusinessPremisesLease` against ``authority``."""
    selected = require_explicit_authority(authority, subject="create_business_premises_lease")
    fields: dict[str, object] = {
        "situacion_inmueble": situacion_inmueble,
        "referencia_catastral": referencia_catastral,
    }
    lease = BusinessPremisesLease.model_validate(fields, context=authority_context(selected))
    return lease.validate_governed_facts(selected)


def load_business_premises_lease(
    data: object,
    *,
    authority: GovernedFactSource,
) -> BusinessPremisesLease:
    """Hydrate and govern-validate one :class:`BusinessPremisesLease` against ``authority``."""
    selected = require_explicit_authority(authority, subject="load_business_premises_lease")
    lease = BusinessPremisesLease.model_validate(data, context=authority_context(selected))
    return lease.validate_governed_facts(selected)


def validate_business_premises_lease(
    lease: BusinessPremisesLease,
    *,
    authority: GovernedFactSource,
) -> BusinessPremisesLease:
    """Govern-validate one already-constructed :class:`BusinessPremisesLease` against ``authority``."""
    return validate_governed_model(lease, authority=authority)


def _lease_from_inputs(
    *,
    lease_selected: bool,
    situacion_inmueble: object,
    referencia_catastral: object,
    load: Callable[[object], BusinessPremisesLease],
) -> BusinessPremisesLease | None:
    if type(lease_selected) is not bool:
        raise InvoiceValidationError("lease_selected must be a boolean")
    candidate = load({"situacion_inmueble": situacion_inmueble, "referencia_catastral": referencia_catastral})
    if not lease_selected:
        if candidate.situacion_inmueble is not None or candidate.referencia_catastral is not None:
            raise InvoiceValidationError("premises facts require the business-premises lease choice")
        return None
    return candidate


def business_premises_lease_from_inputs(
    *,
    lease_selected: bool,
    situacion_inmueble: object = None,
    referencia_catastral: object = None,
    authority: GovernedFactSource,
) -> BusinessPremisesLease | None:
    """Convert existing CLI/TUI fields into the one typed aggregate value, govern-validated against ``authority``."""
    return _lease_from_inputs(
        lease_selected=lease_selected,
        situacion_inmueble=situacion_inmueble,
        referencia_catastral=referencia_catastral,
        load=lambda data: load_business_premises_lease(data, authority=authority),
    )


def _normalise_legacy_lease(
    payload: dict[str, object],
    load: Callable[[object], BusinessPremisesLease],
) -> dict[str, object]:
    legacy_fields = ("arrendamiento_local_negocio", "situacion_inmueble", "referencia_catastral")
    if not any(field in payload for field in legacy_fields):
        return payload
    migrated = dict(payload)
    selected = migrated.pop("arrendamiento_local_negocio", False)
    if type(selected) is not bool:
        raise InvoiceValidationError("arrendamiento_local_negocio must be a boolean")
    legacy = _lease_from_inputs(
        lease_selected=selected,
        situacion_inmueble=migrated.pop("situacion_inmueble", None),
        referencia_catastral=migrated.pop("referencia_catastral", None),
        load=load,
    )
    if "business_premises_lease" in migrated:
        nested = migrated["business_premises_lease"]
        if nested is not None and not isinstance(nested, BusinessPremisesLease):
            nested = load(nested)
        if nested != legacy:
            raise InvoiceValidationError("historical and nested business-premises lease facts disagree")
    migrated["business_premises_lease"] = legacy
    return migrated


def normalise_legacy_business_premises_lease(
    payload: dict[str, object],
    *,
    authority: GovernedFactSource,
) -> dict[str, object]:
    """Hydrate historical flat invoice facts into the sole nested lease family.

    Older encrypted catalogues carry these three fields on the invoice. Keep
    their recorded facts, refuse contradictions with a concurrently supplied
    nested family, and emit only the current canonical representation. Each
    lease is govern-validated against ``authority``.
    """
    return _normalise_legacy_lease(payload, lambda data: load_business_premises_lease(data, authority=authority))


def normalise_legacy_business_premises_lease_structural(payload: dict[str, object]) -> dict[str, object]:
    """Hydrate historical flat invoice facts structurally, for a decode that carries no authority.

    The same migration as :func:`normalise_legacy_business_premises_lease`, with
    each lease validated for shape only; governed validation is left to the
    catalogue pass that follows the decode.
    """
    return _normalise_legacy_lease(payload, BusinessPremisesLease.model_validate)


__all__ = [
    "SITUACIONES_CON_REFERENCIA_CATASTRAL",
    "BusinessPremisesLease",
    "SituacionInmueble",
    "business_premises_lease_from_inputs",
    "create_business_premises_lease",
    "lease_reference_fit_finding",
    "lease_reference_situation_finding",
    "load_business_premises_lease",
    "normalise_legacy_business_premises_lease",
    "normalise_legacy_business_premises_lease_structural",
    "require_situacion_inmueble",
    "validate_business_premises_lease",
]
