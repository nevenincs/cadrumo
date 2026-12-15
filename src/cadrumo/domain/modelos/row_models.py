"""Typed CLI row models for multi-row informational modelos.

Provides strictly-validated pydantic row shapes for operator-supplied
detail rows on modelos whose filing content is a list of repeating
records rather than a set of scalar casilla values.

Supported row types:

* ``Modelo184MemberRow`` — atribución member for modelo 184
  (``--row miembro nif=X share=Y importe=Z``)
* ``Modelo232VinculadaRow`` — operación vinculada for modelo 232
  (``--row vinculada nif=X tipo_vinculacion=Y importe=Z metodo=M pais=P``)
* ``Modelo349OperadorRow`` — operador row for modelo 349
  (``--row operador codigo_pais=DE nif_comunitario=DE123456789 razon_social=X clave_operacion=E importe=Y``)
  Used when no collectible-invoice ledger exists; maps directly to the
  operator record layout.
* ``Modelo349RectificacionRow`` — rectificación intracomunitaria for modelo 349
  (``--row rectificacion codigo_pais=DE nif_comunitario=DE123456789 razon_social=X``
  ``clave_operacion=E ejercicio=2025 periodo=2T base_rectificada=Y base_anterior=Z``)
  Used when the operator declares Tipo-2 rectification records directly.
* ``Modelo210AgrupacionRentaRow`` — one component renta in an annual
  Modelo 210 agrupación (period ``0A``). The row retains the official
  two-digit renta code and the statutory grouping keys; it is evidence
  only and never an alternate arithmetic input.

These models are the CLI boundary layer. They validate operator input
before being carried into ``detail_rows`` on the ``CalculationRevision``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, NoReturn, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ...core.country_code import COUNTRY_CODE_LENGTH
from ...core.errors.hierarchy import CadrumoError, pydantic_validation_boundary
from ...core.filing_year import is_four_digit_year
from ...core.irnr import M210PayerMode
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.time.clock import today_madrid
from ...core.unit_proportion import UnitProportion
from ..calculations.registry.authority import PinnedAuthorityOperation
from ..calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ..calculations.registry.form_codes import require_form_width_for, resolve_form_codes
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.nif_iva_catalogue import resolve_nif_iva_catalogue
from ..calculations.registry.schema_base import DateAxis
from ..transactions.m210_income_classification import resolve_m210_payer_mode
from .m156_rows import Modelo156AfiliadoRow

# ---------------------------------------------------------------------------
# Shared type aliases
# ---------------------------------------------------------------------------

_NifStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
_NameStr = Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)]
_RequiredNameStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
_IsoCountryCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=COUNTRY_CODE_LENGTH, max_length=COUNTRY_CODE_LENGTH),
]
_M210OfficialTipoRentaCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]


def _registry_detail_catalogue(
    *,
    effective_date: date,
    filing_year: int | None = None,
    period: str | None = None,
    operation: GovernedFactSource | None = None,
) -> tuple[Mapping[str, str], frozenset[str]]:
    """Resolve detail-row declarations and an explicitly selected M349 revision.

    The mapping fact is date-scoped, while M349 period membership belongs to the
    selected filing coordinate.  Callers validating M349 therefore provide both
    ``filing_year`` and ``period``; M210 grouping callers only need the dated
    mapping fact and leave the M349 projection absent.
    """
    as_of = effective_date
    authority = require_governed_fact_authority(operation, subject="detail-row registry resolution")
    if (filing_year is None) != (period is None):
        raise ValueError("M349 registry selection requires both filing_year and period")
    periods = frozenset[str]()
    if filing_year is not None and period is not None:
        periods = _m349_detail_periods(authority, effective_date=as_of, filing_year=filing_year, period=period)
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id="detail-m349-m210-catalogues",
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=as_of,
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise ValueError("detail M349/M210 catalogue must resolve as a mapping fact")
    declarations = {str(entry.key): str(entry.value) for entry in resolved.payload.entries}
    return declarations, periods


def _m349_detail_periods(
    authority: GovernedFactSource,
    *,
    effective_date: date,
    filing_year: int,
    period: str,
) -> frozenset[str]:
    if not isinstance(authority, PinnedAuthorityOperation):
        raise ValueError("M349 registry selection requires a generation-pinned authority operation")
    m349_revision = authority.revision_for_context(
        "349",
        filing_year=filing_year,
        period=period,
        on=effective_date,
    )
    if not m349_revision.period_selector.declared_periods:
        raise ValueError("selected M349 registry revision must declare detail-row scope")
    return frozenset(m349_revision.period_selector.declared_periods)


def _required_detail_declaration(declarations: Mapping[str, str], key: str) -> str:
    try:
        return declarations[key]
    except KeyError as exc:
        raise ValueError(f"detail registry declaration is missing: {key}") from exc


def _detail_values(declarations: Mapping[str, str], key: str) -> frozenset[str]:
    return frozenset(
        value.strip() for value in _required_detail_declaration(declarations, key).split(",") if value.strip()
    )


def resolve_detail_row_owning_modelos(
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> Mapping[str, str]:
    """Project registry-declared ownership for every typed detail-row token."""
    declarations, _ = _registry_detail_catalogue(effective_date=effective_date, operation=authority)
    prefix = "detail_row."
    suffix = ".owning_modelo"
    ownership: dict[str, str] = {}
    for key, value in declarations.items():
        if not key.startswith(prefix) or not key.endswith(suffix):
            continue
        row_type = key[len(prefix) : -len(suffix)]
        if not row_type or not value.strip():
            raise ValueError(f"detail registry declaration has invalid row ownership: {key!r}")
        ownership[row_type] = value.strip()
    if not ownership:
        raise ValueError("detail registry declaration is missing row ownership")
    return ownership


def resolve_detail_bearing_modelos(
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> frozenset[str]:
    """Project the registry's repeated-detail modelo membership declaration."""
    declarations, _ = _registry_detail_catalogue(effective_date=effective_date, operation=authority)
    return _detail_values(declarations, "detail_bearing_modelos")


# ---------------------------------------------------------------------------
# Modelo 184 - atribucion de rentas member row
#
# Legal authority: Orden HAP/2250/2015 art. 3; Ley 35/2006 arts. 86-89.
# One row per miembro (socio / comunero / partícipe) of the entity.
# ---------------------------------------------------------------------------


_M184_FORM_CODES_FACT = "modelo-184-member-form-codes"
#: Each coded row field and the fact key declaring its codes.
_M184_CODED_FIELDS = {
    "clave": "clave.codes",
    "subclave": "subclave.codes",
    "naturaleza_inmueble": "naturaleza_inmueble.codes",
    "situacion_inmueble": "situacion_inmueble.codes",
    "clave_declarado": "clave_declarado.codes",
}


class Modelo184MemberRow(BaseModel):
    """One (member, clave, subclave) atribución row for Modelo 184.

    The socio record's own diseño repeats per clave or subclave with an
    importe declared, not per member alone, so this row's identity is
    ``(nif, clave, subclave)`` rather than ``nif`` alone -- the same shape 349's
    ``operador`` row already carries via its ``clave_operacion`` axis.

    Fields mirror the per-record Tipo-2 layout declared in the M184
    ``bindings/0001-bindings.toml`` atribucion_member source block.

    Parity assertions:

    * ``nif`` → ``member_tax_id`` (binding: modelo-184-member-row-nif)
    * ``nombre`` → ``member_legal_name`` (binding: modelo-184-member-row-name)
    * ``porcentaje`` → ``share_percentage`` (binding: modelo-184-member-row-share)
    * ``importe`` → ``base_imponible_assigned`` (binding: modelo-184-member-row-base-assigned)
    * ``pais`` → ``country_code`` (required; never inferred)
    * ``clave`` → ``clave`` (binding: modelo-184-member-row-clave)
    * ``subclave`` → ``subclave`` (binding: modelo-184-member-row-subclave)
    * every clave/subclave-conditional field below mirrors its own
      ``modelo-184-member-row-<field>`` binding.

    Deliberately excluded: the clave-A reducción (its governing article is
    unresolved), provisiones-gastos-dificil-justificacion (computed from the
    entity's own régimen fact, not an operator-declared value), and any clave-E
    eligibility fact (a tracked gap, with no representation in this tree).
    """

    model_config = STRICT_FROZEN_CONFIG

    row_type: Literal["miembro"] = "miembro"
    nif: _NifStr
    nombre: _NameStr = Field(default="")
    # Optional, and deliberately not defaulted to Spain. A default is an
    # INFERENCE about a fact nobody stated, and the inferred value would be the
    # one that makes the member domestic -- a foreign member silently declared as
    # Spanish is the direction AEAT reconciles against what that member itself
    # declared.
    #
    # Absent rather than required because the profile-driven producer has no
    # country to supply: the atribucion socio facts carry nif, name, share and
    # base and no territory at all. Demanding one here would refuse every
    # profile-resolved row while naming a fact no surface records, which is a
    # refusal nobody can answer.
    pais: _IsoCountryCode | None = None
    porcentaje: Decimal = Field(description="Share percentage in the entity [0, 100]")
    importe: Decimal = Field(description="Attributed income/base imponible in EUR")

    # (member, clave, subclave) repetition axis. clave is required -- the
    # socio record's own diseño has no row without one; subclave is optional
    # because claves C and E carry no subclave table at all.
    clave: str = Field(min_length=1)
    subclave: str | None = None

    # Always-present-per-row facts, independent of clave.
    codigo_provincia: Annotated[str, StringConstraints(strip_whitespace=True, max_length=16)] | None = None
    miembro_a_31_diciembre: bool | None = None
    dias_miembro: int | None = Field(default=None, ge=0)
    domicilio_fiscal: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None

    # Clave-C inmueble sub-block.
    naturaleza_inmueble: str | None = None
    situacion_inmueble: str | None = None
    referencia_catastral: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] | None = None
    clave_declarado: str | None = None
    porcentaje_titularidad_inmueble: Decimal | None = None
    dias_arrendamiento: int | None = Field(default=None, ge=0)

    # The reducción field (diseño positions 109-119); the registry declares which
    # claves and subclaves bear it.
    reduccion: Decimal | None = None

    # Clave-D subclave 03/04 rendimiento-neto fields (estimación objetiva).
    rendimiento_neto_previo_eo: Decimal | None = None
    rendimiento_neto_minorado_agricola_eo: Decimal | None = None

    @field_validator("dias_miembro", "dias_arrendamiento")
    @classmethod
    def _days_fit_a_leap_year(cls, value: int | None) -> int | None:
        if value is not None and value > 366:
            raise ValueError("a day count cannot exceed the days of a leap year")
        return value

    @field_validator("pais")
    @classmethod
    def _pais_uppercase_alpha(cls, value: str | None) -> str | None:
        # ``pais`` is optional on THIS row for the reason recorded on the field
        # above: the profile-driven producer has no country to supply, so a
        # missing one is a declared state rather than a malformed value. The
        # shape check therefore applies to a present value only.
        if value is None:
            return value
        if value != value.upper() or not value.replace(" ", "").isalpha():
            raise ValueError("pais must be an uppercase two-letter ISO 3166-1 country code (e.g. ES, DE, FR)")
        return value

    @field_validator("porcentaje")
    @classmethod
    def _porcentaje_within_bounds(cls, value: Decimal) -> Decimal:
        if value < Decimal("0") or value > Decimal("100"):
            raise ValueError(f"porcentaje must be within [0, 100]; got {value}")
        return value

    @field_validator("porcentaje_titularidad_inmueble")
    @classmethod
    def _porcentaje_titularidad_within_bounds(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (value < Decimal("0") or value > Decimal("100")):
            raise ValueError(f"porcentaje_titularidad_inmueble must be within [0, 100]; got {value}")
        return value

    @field_validator("nif")
    @classmethod
    def _nif_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("nif cannot be blank")
        return value.upper()

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate Modelo 184 coded fields and province width against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo184MemberRow.validate_governed_facts")
        require_form_width_for(self.codigo_provincia, "m184.row.provincia_digits", authority=selected)
        codes = resolve_form_codes(_M184_FORM_CODES_FACT, authority=selected)
        for name, key in _M184_CODED_FIELDS.items():
            value = getattr(self, name)
            if value is not None and value not in codes.codes(key):
                raise ValueError(f"{name} is not a code the Modelo 184 record design declares")
        if self.subclave is not None and self.clave not in codes.codes("subclave.bearing_claves"):
            raise ValueError(f"clave {self.clave!r} carries no subclave table; leave subclave unset")
        bearing = codes.codes("reduccion.bearing")
        if self.reduccion is not None and not {self.clave, f"{self.clave}:{self.subclave}"} & bearing:
            raise ValueError(f"clave {self.clave!r} subclave {self.subclave!r} carries no reducción")
        return self


# ---------------------------------------------------------------------------
# Modelo 232 - operacion vinculada row
#
# Legal authority: Orden HFP/816/2017 art. 3; Ley 27/2014 art. 18;
# RD 634/2015 art. 13 (LIS transfer pricing).
# One row per related-party transaction group.
# ---------------------------------------------------------------------------

# The three coded fields' value sets are AEAT's published Tablas A, C and B of
# the record design, held by the registry. A blank is the design's own state: the
# whole block is conditional, and a default code would declare a relationship the
# taxpayer never stated.


def _normalise_m232_codigo(value: object) -> object:
    """Normalise an operator code token without reading ambient governed facts."""
    return value.upper() if isinstance(value, str) else value


class Modelo232VinculadaRow(BaseModel):
    """One operación vinculada row for Modelo 232.

    Row ``n`` fills the ``n``-th of the positional related-party slots the
    revision declares (casillas ``vinculada-<n>-*``) through
    :func:`~domain.modelos.m232_row_materialisation.m232_related_party_row_casilla_values`.

    The three coded fields carry the closed catalogues AEAT's diseño de
    registro DR23200 publishes as Tablas A, C and B — off-catalogue codes are
    refused by explicit governed validation rather than travelling into a fichero
    field that cannot hold them.
    """

    model_config = STRICT_FROZEN_CONFIG

    row_type: Literal["vinculada"] = "vinculada"
    nif: _NifStr
    nombre: _NameStr = Field(default="")
    # Required, and deliberately not defaulted to Spain. The row is built from
    # operator-supplied key-value pairs, so a default is an INFERENCE about a
    # fact the operator did not state -- and the inferred value would be the one
    # that makes the row domestic. A foreign member or a cross-border related-party
    # operation silently declared as Spanish is the direction AEAT reconciles
    # against what the counterparty itself declared.
    pais: _IsoCountryCode
    tipo_vinculacion: Annotated[
        str,
        BeforeValidator(_normalise_m232_codigo),
    ] = ""
    tipo_operacion: Annotated[
        str,
        BeforeValidator(_normalise_m232_codigo),
    ] = ""
    metodo: Annotated[
        str,
        BeforeValidator(_normalise_m232_codigo),
    ] = ""
    importe: Decimal

    @field_validator("pais")
    @classmethod
    def _pais_uppercase_alpha(cls, value: str) -> str:
        if value != value.upper() or not value.replace(" ", "").isalpha():
            raise ValueError("pais must be an uppercase two-letter ISO 3166-1 country code (e.g. ES, DE, FR)")
        return value

    @field_validator("nif")
    @classmethod
    def _nif_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("nif cannot be blank")
        return value.upper()

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate Tabla A/B/C code tokens against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo232VinculadaRow.validate_governed_facts")
        codes = resolve_form_codes("form-row-codes", authority=selected)
        for field_name, key in (
            ("tipo_vinculacion", "m232.tipo_vinculacion.codes"),
            ("tipo_operacion", "m232.tipo_operacion.codes"),
            ("metodo", "m232.metodo_valoracion.codes"),
        ):
            token = getattr(self, field_name)
            if token and token not in codes.codes(key):
                accepted = ", ".join(sorted(codes.codes(key)))
                raise ValueError(f"{field_name} must be blank or one of {accepted}; got {token!r}")
        return self


# ---------------------------------------------------------------------------
# Modelo 349 - operador intracomunitario row (manual-entry path)
#
# The selected registry revision owns operation codes, country-prefix rules,
# and period applicability. This module retains the row/type boundary and
# generic shape validation only.
# ---------------------------------------------------------------------------


Modelo349ClaveOperacionValue = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1),
]
"""Typed one-character operation-key shell; the selected registry owns its values."""
# MappingFactQuery consumes the selected detail/M349/M210 declarations.


class Modelo349CountryPrefixContextError(CadrumoError):
    """A Modelo 349 country prefix is invalid for the filing context."""

    def __init__(
        self,
        *,
        country_code: str,
        clave_operacion: str,
        filing_year: int,
        period: str,
        reason: str,
        no_recovery_outcome: Literal[NoRecoveryOutcome.OPERATOR_DECISION],
    ) -> None:
        """Record the prefix, the operation and the period that made it invalid.

        The filer stated the row, and a different prefix or operation key would be admitted,
        so the refusal asks for the filer's decision; ``no_recovery_outcome`` states that.
        """
        self.no_recovery_outcome = no_recovery_outcome
        self.country_code = country_code
        self.clave_operacion = clave_operacion
        self.filing_year = filing_year
        self.period = period
        self.reason = reason
        super().__init__(
            translated_message="errors.refused.modelo_349_country_prefix_context",
            context={
                "country_code": country_code,
                "clave_operacion": clave_operacion,
                "filing_year": filing_year,
                "period": period,
                "reason": reason,
            },
        )


def _validate_m349_codigo_pais(value: str) -> str:
    """Require an uppercase two-letter ISO 3166-1 country code for an M349 row."""
    if value != value.upper() or not value.replace(" ", "").isalpha():
        raise ValueError("codigo_pais must be an uppercase two-letter ISO 3166-1 country code (e.g. DE, FR, IT)")
    return value


def _validate_m349_nif_comunitario(value: str) -> str:
    """Require a non-blank comunitario NIF for an M349 row, normalised to upper case."""
    if not value.strip():
        raise ValueError("nif_comunitario cannot be blank")
    return value.upper()


class Modelo349OperadorRow(BaseModel):
    """One typed operator row for Modelo 349 manual-entry input."""

    model_config = STRICT_FROZEN_CONFIG

    row_type: Literal["operador"] = "operador"
    codigo_pais: _IsoCountryCode
    nif_comunitario: _NifStr
    razon_social: _RequiredNameStr | None
    """The name the operador is filed under; ``None`` while its party has no declared filing name.

    A row without it is still the calculated row: its export refuses until the
    person declares the name.
    """
    clave_operacion: Modelo349ClaveOperacionValue
    importe: Decimal = Field(description="Base imponible o importe de la operacion en EUR")

    @field_validator("codigo_pais")
    @classmethod
    def _codigo_pais_uppercase_alpha(cls, value: str) -> str:
        return _validate_m349_codigo_pais(value)

    @field_validator("nif_comunitario")
    @classmethod
    def _nif_comunitario_not_blank(cls, value: str) -> str:
        return _validate_m349_nif_comunitario(value)

    @field_validator("importe")
    @classmethod
    def _importe_non_negative(cls, value: Decimal) -> Decimal:
        if value < Decimal("0"):
            raise ValueError(f"importe must be non-negative; got {value}")
        return value


class Modelo349RectificacionRow(BaseModel):
    """One typed rectification row for Modelo 349 manual-entry input."""

    model_config = STRICT_FROZEN_CONFIG

    row_type: Literal["rectificacion"] = "rectificacion"
    codigo_pais: _IsoCountryCode
    nif_comunitario: _NifStr
    razon_social: _RequiredNameStr | None
    """The name the operador is filed under; ``None`` while its party has no declared filing name.

    A row without it is still the calculated row: its export refuses until the
    person declares the name.
    """
    clave_operacion: Modelo349ClaveOperacionValue
    ejercicio: Annotated[str, StringConstraints(strip_whitespace=True)]
    periodo: str
    base_rectificada: Decimal = Field(description="Base imponible o importe rectificado en EUR")
    base_anterior: Decimal = Field(description="Base imponible declarada anteriormente en EUR")

    @field_validator("codigo_pais")
    @classmethod
    def _codigo_pais_uppercase_alpha(cls, value: str) -> str:
        return _validate_m349_codigo_pais(value)

    @field_validator("nif_comunitario")
    @classmethod
    def _nif_comunitario_not_blank(cls, value: str) -> str:
        return _validate_m349_nif_comunitario(value)

    @field_validator("periodo", mode="before")
    @classmethod
    def _periodo_uppercase(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("ejercicio")
    @classmethod
    def _ejercicio_four_digit_year(cls, value: str) -> str:
        if not (value.isdigit() and is_four_digit_year(int(value))):
            raise ValueError("ejercicio must be a four-digit year")
        return value

    @field_validator("base_rectificada", "base_anterior")
    @classmethod
    def _bases_non_negative(cls, value: Decimal) -> Decimal:
        if value < Decimal("0"):
            raise ValueError("rectification bases must be non-negative")
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate rectified period membership against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo349RectificacionRow.validate_governed_facts")
        year = int(self.ejercicio)
        _, periods = _registry_detail_catalogue(
            effective_date=date(year, 12, 31),
            filing_year=year,
            period=self.periodo,
            operation=selected,
        )
        if self.periodo not in periods:
            accepted = ", ".join(repr(member) for member in sorted(periods))
            raise ValueError(f"periodo must be one of {accepted}; got {self.periodo!r}")
        return self


def validate_m349_nif_format(
    nif: str,
    pais: str,
    *,
    authority: GovernedFactSource,
) -> bool:
    """Return whether ``nif`` has the NIF-IVA structure Modelo 349 accepts for ``pais``."""
    selected = require_governed_fact_authority(authority, subject="Modelo 349 NIF validation")
    normalized_pais = pais.upper()
    normalized_nif = nif.upper()
    if not normalized_nif.startswith(normalized_pais):
        return False
    # Post-Brexit UK has no entry in the EU NIF-IVA authority; Modelo 349 keeps
    # its own registry-declared shape for the transition prefix.
    declarations, _ = _registry_detail_catalogue(effective_date=today_madrid(), operation=selected)
    if normalized_pais == _required_detail_declaration(declarations, "m349.transition.prefix"):
        pattern = re.compile(_required_detail_declaration(declarations, "m349.transition.nif_pattern"))
        return bool(pattern.match(normalized_nif))
    spec = resolve_nif_iva_catalogue(authority=selected).format_for_country(normalized_pais)
    if spec is None:
        return False
    return bool(spec.pattern.match(normalized_nif))


def validate_m349_country_prefix_context(
    *,
    country_code: str,
    clave_operacion: str,
    filing_year: int,
    period: str,
    is_rectification: bool = False,
    rectified_year: int | None = None,
    rectified_period: str | None = None,
    authority: GovernedFactSource | None = None,
) -> None:
    """Validate the post-Brexit ``GB`` / ``XI`` prefix rules for one Modelo 349 row.

    AEAT's Modelo 349 instructions keep ``XI`` for Northern Ireland goods
    operations from the transition year onward and exclude the service keys
    from it. ``GB`` stays valid only for rectifications of pre-transition
    periods and for the transition year's first periods, never for service
    keys. The transition year, first periods and service keys are
    registry-declared.
    """
    declarations, periods = _registry_detail_catalogue(
        effective_date=date(filing_year, 12, 31),
        filing_year=filing_year,
        period=period,
        operation=authority,
    )
    operation_keys = _detail_values(declarations, "m349.operation_keys")
    _required_detail_declaration(declarations, "m349.country_prefixes")
    service_keys = _detail_values(declarations, "m349.service_keys")
    first_periods = _detail_values(declarations, "m349.transition.first_periods")
    transition_year = int(_required_detail_declaration(declarations, "m349.transition.year"))
    normalized_period = _normalise_m349_period(period)
    if normalized_period not in periods:
        raise ValueError(f"M349 period is not declared by the selected registry: {period!r}")
    clave = clave_operacion.strip().upper()
    if clave not in operation_keys:
        raise ValueError(f"M349 operation key is not declared by the selected registry: {clave_operacion!r}")
    country = country_code.strip().upper()
    rectified_period_code = _normalise_m349_period(rectified_period) if rectified_period is not None else None
    goods_only_prefix = _required_detail_declaration(declarations, "m349.goods_only_prefix")
    if country == goods_only_prefix:
        _validate_m349_goods_only_prefix(
            country=country,
            clave=clave,
            filing_year=filing_year,
            period=normalized_period,
            is_rectification=is_rectification,
            rectified_year=rectified_year,
            transition_year=transition_year,
            service_keys=service_keys,
        )
        return
    if country != _required_detail_declaration(declarations, "m349.transition.prefix"):
        return
    _validate_m349_transition_prefix(
        country=country,
        clave=clave,
        filing_year=filing_year,
        period=normalized_period,
        is_rectification=is_rectification,
        rectified_year=rectified_year,
        rectified_period_code=rectified_period_code,
        transition_year=transition_year,
        first_periods=first_periods,
        service_keys=service_keys,
    )


def _refuse_m349_country_prefix_context(
    *,
    country: str,
    clave: str,
    filing_year: int,
    period: str,
    reason: str,
) -> NoReturn:
    raise Modelo349CountryPrefixContextError(
        country_code=country,
        clave_operacion=clave,
        filing_year=filing_year,
        period=period,
        reason=reason,
        no_recovery_outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )


def _validate_m349_goods_only_prefix(
    *,
    country: str,
    clave: str,
    filing_year: int,
    period: str,
    is_rectification: bool,
    rectified_year: int | None,
    transition_year: int,
    service_keys: frozenset[str],
) -> None:
    if clave in service_keys:
        _refuse_m349_country_prefix_context(
            country=country,
            clave=clave,
            filing_year=filing_year,
            period=period,
            reason="Northern Ireland prefix XI is not accepted for service keys",
        )
    if is_rectification and rectified_year is not None and rectified_year < transition_year:
        _refuse_m349_country_prefix_context(
            country=country,
            clave=clave,
            filing_year=filing_year,
            period=period,
            reason="pre-transition rectifications use GB, not XI",
        )
    if not is_rectification and filing_year < transition_year:
        _refuse_m349_country_prefix_context(
            country=country,
            clave=clave,
            filing_year=filing_year,
            period=period,
            reason="XI applies only from the transition year onward",
        )


def _validate_m349_transition_prefix(
    *,
    country: str,
    clave: str,
    filing_year: int,
    period: str,
    is_rectification: bool,
    rectified_year: int | None,
    rectified_period_code: str | None,
    transition_year: int,
    first_periods: frozenset[str],
    service_keys: frozenset[str],
) -> None:
    if is_rectification:
        if _m349_rectification_uses_legacy_prefix(rectified_year, transition_year):
            return
        if _m349_rectification_uses_transition_prefix(
            rectified_year,
            rectified_period_code,
            transition_year=transition_year,
            first_periods=first_periods,
            clave=clave,
            service_keys=service_keys,
        ):
            return
        _refuse_m349_country_prefix_context(
            country=country,
            clave=clave,
            filing_year=filing_year,
            period=period,
            reason="GB is limited to pre-transition rectifications and the transition year's first periods",
        )
    if filing_year < transition_year:
        return
    if _m349_ordinary_operation_uses_transition_prefix(
        filing_year,
        period,
        transition_year=transition_year,
        first_periods=first_periods,
        clave=clave,
        service_keys=service_keys,
    ):
        return
    _refuse_m349_country_prefix_context(
        country=country,
        clave=clave,
        filing_year=filing_year,
        period=period,
        reason="GB is not accepted for post-transition ordinary operations",
    )


def _m349_rectification_uses_legacy_prefix(rectified_year: int | None, transition_year: int) -> bool:
    return rectified_year is not None and rectified_year < transition_year


def _m349_rectification_uses_transition_prefix(
    rectified_year: int | None,
    rectified_period: str | None,
    *,
    transition_year: int,
    first_periods: frozenset[str],
    clave: str,
    service_keys: frozenset[str],
) -> bool:
    return rectified_year == transition_year and rectified_period in first_periods and clave not in service_keys


def _m349_ordinary_operation_uses_transition_prefix(
    filing_year: int,
    period: str,
    *,
    transition_year: int,
    first_periods: frozenset[str],
    clave: str,
    service_keys: frozenset[str],
) -> bool:
    return filing_year == transition_year and period in first_periods and clave not in service_keys


def _normalise_m349_period(period: str | None) -> str:
    if period is None:
        return ""
    token = period.strip().upper()
    if len(token) == 1 and token.isdigit():
        return f"0{token}"
    return token


def m349_nif_number_for_export(nif: str, pais: str, *, authority: GovernedFactSource) -> str:
    """Return the BOE NIF subfield without the separate country-code prefix.

    Modelo 349 operator records split the IVA identifier into ``codigo_pais``
    and ``nif_comunitario`` fields. The CLI accepts and validates the full
    prefixed IVA identifier for operator ergonomics, but the fixed-width export
    must write only the number part into positions 78-92.
    """
    normalized_pais = pais.upper()
    normalized_nif = nif.upper()
    if not validate_m349_nif_format(normalized_nif, normalized_pais, authority=authority):
        raise ValueError(
            f"nif_comunitario {nif} does not match the expected NIF-IVA format for country {pais}",
        )
    return normalized_nif[len(normalized_pais) :]


# ---------------------------------------------------------------------------
# Modelo 210 - annual grouped-renta rows
#
# The selected registry revision owns the grouping catalogue and its
# applicability rules. This module retains the row shape and generic
# cross-row mechanics only.
# ---------------------------------------------------------------------------


class Modelo210AgrupacionRentaRow(BaseModel):
    """One typed component row in an annual Modelo 210 grouping."""

    model_config = STRICT_FROZEN_CONFIG

    row_type: Literal["agrupacion_renta"] = "agrupacion_renta"
    source_id: _RequiredNameStr
    tipo_renta_code: _M210OfficialTipoRentaCode
    importe: Decimal = Field(ge=Decimal("0"), description="Non-negative individual renta amount in EUR")
    tipo_gravamen: UnitProportion = Field(
        description="Applicable tax-rate fraction (for example, 0.24 for 24%)",
    )
    pagador_mode: M210PayerMode
    pagador_id: _RequiredNameStr | None = None
    deriva_de_bien_derecho: bool
    bien_derecho_id: _RequiredNameStr | None = None

    @field_validator("pagador_mode", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _project_pagador_mode(cls, value: object) -> M210PayerMode:
        """Project the structural payer-mode token without reading ambient governed facts."""
        if isinstance(value, M210PayerMode):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if stripped:
                return M210PayerMode.from_registry(stripped)
        raise ValueError("payer-mode token must be a non-blank string or M210PayerMode")

    @field_validator("tipo_renta_code")
    @classmethod
    def _tipo_renta_code_has_shape(cls, value: str) -> str:
        code = value.strip()
        if not code.isdecimal():
            raise ValueError("tipo_renta_code must be a two-character numeric code")
        return code

    @model_validator(mode="after")
    def _typed_identity_contract(self) -> Modelo210AgrupacionRentaRow:
        if self.deriva_de_bien_derecho:
            if self.bien_derecho_id is None:
                raise ValueError("a renta derived from a bien or derecho requires bien_derecho_id")
        elif self.bien_derecho_id is not None:
            raise ValueError("bien_derecho_id is only valid when deriva_de_bien_derecho is true")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate tipo_renta width and payer mode declaration against ``authority``."""
        selected = require_explicit_authority(
            authority,
            subject="Modelo210AgrupacionRentaRow.validate_governed_facts",
        )
        require_form_width_for(self.tipo_renta_code, "m210.tipo_renta_digits", authority=selected)
        if isinstance(selected, PinnedAuthorityOperation):
            resolve_m210_payer_mode(self.pagador_mode, operation=selected)
        else:
            declarations, _ = _registry_detail_catalogue(effective_date=today_madrid(), operation=selected)
            declared_modes = tuple(
                token.strip()
                for token in _required_detail_declaration(declarations, "m210.payer_modes").split(",")
                if token.strip()
            )
            if self.pagador_mode.value not in declared_modes:
                raise ValueError(
                    f"payer-mode token {self.pagador_mode.value!r} is not declared by the selected registry"
                )
        return self


class Modelo210AgrupacionRentaRowsError(CadrumoError):
    """A Modelo 210 annual grouped-renta set violates row compatibility."""

    def __init__(self, *, reason: str = "unspecified", detail: str = "") -> None:
        """Record which row compatibility rule the row set broke."""
        self.reason = reason
        self.detail = detail
        super().__init__(f"Modelo 210 annual agrupación rows are invalid ({reason}): {detail}")


def _require_nonempty_agrupacion(rows: Sequence[Modelo210AgrupacionRentaRow]) -> None:
    if not rows:
        raise Modelo210AgrupacionRentaRowsError(
            reason="empty_group",
            detail="period 0A requires at least one grouped-renta component",
        )


def _require_unique_agrupacion_source_ids(rows: Sequence[Modelo210AgrupacionRentaRow]) -> None:
    source_ids = tuple(row.source_id for row in rows)
    if len(set(source_ids)) != len(source_ids):
        raise Modelo210AgrupacionRentaRowsError(
            reason="duplicate_source_id",
            detail="each grouped-renta component must carry a unique stable source_id",
        )


def _resolve_single_agrupacion_tipo_renta_code(rows: Sequence[Modelo210AgrupacionRentaRow]) -> str:
    codes = {row.tipo_renta_code for row in rows}
    if len(codes) != 1:
        raise Modelo210AgrupacionRentaRowsError(
            reason="mixed_tipo_renta_code",
            detail=f"components use more than one official code: {', '.join(sorted(codes))}",
        )
    return next(iter(codes))


def _require_annual_agrupacion_code(
    code: str,
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> None:
    declarations, _ = _registry_detail_catalogue(effective_date=effective_date, operation=authority)
    if code not in _detail_values(declarations, "m210.annual_grouping_codes"):
        raise Modelo210AgrupacionRentaRowsError(
            reason="annual_code_not_lease_or_sublease",
            detail=f"period 0A groups only the registry-declared lease/sublease codes, got {code}",
        )


def _require_single_agrupacion_tipo_gravamen(rows: Sequence[Modelo210AgrupacionRentaRow]) -> None:
    rates = {row.tipo_gravamen for row in rows}
    if len(rates) != 1:
        raise Modelo210AgrupacionRentaRowsError(
            reason="mixed_tipo_gravamen",
            detail=f"components use more than one tax rate: {', '.join(str(rate) for rate in sorted(rates))}",
        )


def _require_shared_agrupacion_bien_derecho(rows: Sequence[Modelo210AgrupacionRentaRow]) -> None:
    if not all(row.deriva_de_bien_derecho and row.bien_derecho_id is not None for row in rows):
        raise Modelo210AgrupacionRentaRowsError(
            reason="missing_bien_derecho",
            detail="annual lease/sublease grouping requires an identified shared bien or derecho",
        )
    bienes_derechos = {row.bien_derecho_id for row in rows}
    if len(bienes_derechos) != 1:
        raise Modelo210AgrupacionRentaRowsError(
            reason="mixed_bien_derecho",
            detail="components derive from more than one bien or derecho",
        )


def _validate_agrupacion_payer_grouping(
    rows: Sequence[Modelo210AgrupacionRentaRow],
    code: str,
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> None:
    declarations, _ = _registry_detail_catalogue(effective_date=effective_date, operation=authority)
    _required_detail_declaration(declarations, "m210.grouping_period")
    payer_mode_declarations = _payer_mode_declarations(declarations)
    if _validate_declared_agrupacion_payer_mode(rows, code, payer_mode_declarations):
        return
    _require_single_agrupacion_payer(rows, code, payer_mode_declarations)


def _payer_mode_declarations(declarations: Mapping[str, str]) -> dict[str, str]:
    return {
        key.removeprefix("m210.code").removesuffix(".payer_mode"): value
        for key, value in declarations.items()
        if key.startswith("m210.code") and key.endswith(".payer_mode")
    }


def _validate_declared_agrupacion_payer_mode(
    rows: Sequence[Modelo210AgrupacionRentaRow],
    code: str,
    payer_mode_declarations: Mapping[str, str],
) -> bool:
    required_mode = payer_mode_declarations.get(code)
    if required_mode is None:
        return False
    if any(row.pagador_mode.value != required_mode for row in rows):
        raise Modelo210AgrupacionRentaRowsError(
            reason="payer_mode_not_declared",
            detail="M210 payer mode does not match the selected registry declaration",
        )
    return True


def _require_single_agrupacion_payer(
    rows: Sequence[Modelo210AgrupacionRentaRow],
    code: str,
    payer_mode_declarations: Mapping[str, str],
) -> None:
    if any(row.pagador_mode.value in payer_mode_declarations.values() for row in rows):
        raise Modelo210AgrupacionRentaRowsError(
            reason="payer_mode_not_declared",
            detail=f"M210 code {code} declares no multiple-payer exception",
        )
    payer_ids = {row.pagador_id for row in rows}
    if None in payer_ids or len(payer_ids) != 1:
        raise Modelo210AgrupacionRentaRowsError(
            reason="mixed_pagador",
            detail="an annual group without a multiple-payer exception must share one identified payer",
        )


def validate_m210_agrupacion_renta_rows(
    rows: Sequence[Modelo210AgrupacionRentaRow],
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> None:
    """Validate a grouped-renta row set against one dated registry catalogue."""
    _require_nonempty_agrupacion(rows)
    _require_unique_agrupacion_source_ids(rows)
    code = _resolve_single_agrupacion_tipo_renta_code(rows)
    _require_annual_agrupacion_code(code, effective_date=effective_date, authority=authority)
    _require_single_agrupacion_tipo_gravamen(rows)
    _require_shared_agrupacion_bien_derecho(rows)
    _validate_agrupacion_payer_grouping(rows, code, effective_date=effective_date, authority=authority)


# ---------------------------------------------------------------------------
# Discriminated union — single type accepted by the CLI --row argument
# ---------------------------------------------------------------------------

ModeloDetailRow = (
    Modelo156AfiliadoRow
    | Modelo184MemberRow
    | Modelo232VinculadaRow
    | Modelo349OperadorRow
    | Modelo349RectificacionRow
    | Modelo210AgrupacionRentaRow
)

# Detail-bearing model membership is registry-owned; no Python fallback set is
# retained here.


# ---------------------------------------------------------------------------
# Statutory cross-row validations (domain-owned)
# ---------------------------------------------------------------------------


class Modelo184ShareSumError(CadrumoError):
    """Modelo 184 member share percentages do not sum to exactly 100%."""

    def __init__(
        self, *, total: Decimal, count: int, no_recovery_outcome: Literal[NoRecoveryOutcome.OPERATOR_DECISION]
    ) -> None:
        """Record the share total the miembro rows reached, and over how many rows.

        The filer stated the shares and a set that totals 100 would be admitted, so the
        refusal asks for the filer's decision; ``no_recovery_outcome`` states that.
        """
        self.no_recovery_outcome = no_recovery_outcome
        self.total = total
        self.count = count
        super().__init__(
            f"M184 miembro rows: share percentages must sum to exactly 100%; got {total} across {count} rows",
        )


def validate_m184_member_share_sum(rows: Sequence[Modelo184MemberRow]) -> None:
    """Enforce that Modelo 184 member share percentages sum to exactly 100%.

    Only checked when at least one miembro row is present (partial sets are skipped).

    Raises:
        Modelo184ShareSumError: when the share percentages do not total exactly 100.
    """
    if not rows:
        return
    total = sum((row.porcentaje for row in rows), Decimal("0"))
    if total != Decimal("100"):
        raise Modelo184ShareSumError(
            total=total, count=len(rows), no_recovery_outcome=NoRecoveryOutcome.OPERATOR_DECISION
        )


def create_modelo184_member_row(*, authority: GovernedFactSource, **fields: object) -> Modelo184MemberRow:
    """Construct and validate one :class:`Modelo184MemberRow` against ``authority``."""
    return load_governed_model(Modelo184MemberRow, fields, authority=authority)


def load_modelo184_member_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Modelo184MemberRow:
    """Validate serialized ``data`` into a :class:`Modelo184MemberRow` under ``authority``."""
    return load_governed_model(Modelo184MemberRow, data, authority=authority, strict=strict)


def validate_modelo184_member_row(row: Modelo184MemberRow, *, authority: GovernedFactSource) -> Modelo184MemberRow:
    """Validate an existing :class:`Modelo184MemberRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


def create_modelo232_vinculada_row(*, authority: GovernedFactSource, **fields: object) -> Modelo232VinculadaRow:
    """Construct and validate one :class:`Modelo232VinculadaRow` against ``authority``."""
    return load_governed_model(Modelo232VinculadaRow, fields, authority=authority)


def load_modelo232_vinculada_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Modelo232VinculadaRow:
    """Validate serialized ``data`` into a :class:`Modelo232VinculadaRow` under ``authority``."""
    return load_governed_model(Modelo232VinculadaRow, data, authority=authority, strict=strict)


def validate_modelo232_vinculada_row(
    row: Modelo232VinculadaRow,
    *,
    authority: GovernedFactSource,
) -> Modelo232VinculadaRow:
    """Validate an existing :class:`Modelo232VinculadaRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


def create_modelo349_rectificacion_row(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> Modelo349RectificacionRow:
    """Construct and validate one :class:`Modelo349RectificacionRow` against ``authority``."""
    return load_governed_model(Modelo349RectificacionRow, fields, authority=authority)


def load_modelo349_rectificacion_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Modelo349RectificacionRow:
    """Validate serialized ``data`` into a :class:`Modelo349RectificacionRow` under ``authority``."""
    return load_governed_model(Modelo349RectificacionRow, data, authority=authority, strict=strict)


def validate_modelo349_rectificacion_row(
    row: Modelo349RectificacionRow,
    *,
    authority: GovernedFactSource,
) -> Modelo349RectificacionRow:
    """Validate an existing :class:`Modelo349RectificacionRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


def create_modelo210_agrupacion_renta_row(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> Modelo210AgrupacionRentaRow:
    """Construct and validate one :class:`Modelo210AgrupacionRentaRow` against ``authority``."""
    return load_governed_model(Modelo210AgrupacionRentaRow, fields, authority=authority)


def load_modelo210_agrupacion_renta_row(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> Modelo210AgrupacionRentaRow:
    """Validate serialized ``data`` into a :class:`Modelo210AgrupacionRentaRow` under ``authority``."""
    return load_governed_model(Modelo210AgrupacionRentaRow, data, authority=authority, strict=strict)


def validate_modelo210_agrupacion_renta_row(
    row: Modelo210AgrupacionRentaRow,
    *,
    authority: GovernedFactSource,
) -> Modelo210AgrupacionRentaRow:
    """Validate an existing :class:`Modelo210AgrupacionRentaRow` against ``authority``."""
    return validate_governed_model(row, authority=authority)


__all__ = [
    "Modelo184MemberRow",
    "Modelo184ShareSumError",
    "Modelo210AgrupacionRentaRow",
    "Modelo210AgrupacionRentaRowsError",
    "Modelo232VinculadaRow",
    "Modelo349CountryPrefixContextError",
    "Modelo349OperadorRow",
    "Modelo349RectificacionRow",
    "ModeloDetailRow",
    "create_modelo184_member_row",
    "create_modelo210_agrupacion_renta_row",
    "create_modelo232_vinculada_row",
    "create_modelo349_rectificacion_row",
    "load_modelo184_member_row",
    "load_modelo210_agrupacion_renta_row",
    "load_modelo232_vinculada_row",
    "load_modelo349_rectificacion_row",
    "m349_nif_number_for_export",
    "resolve_detail_bearing_modelos",
    "resolve_detail_row_owning_modelos",
    "validate_m184_member_share_sum",
    "validate_m210_agrupacion_renta_rows",
    "validate_m349_country_prefix_context",
    "validate_m349_nif_format",
    "validate_modelo184_member_row",
    "validate_modelo210_agrupacion_renta_row",
    "validate_modelo232_vinculada_row",
    "validate_modelo349_rectificacion_row",
]
