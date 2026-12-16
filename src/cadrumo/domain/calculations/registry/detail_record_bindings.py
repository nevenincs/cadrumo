"""Detail-record row-set registry binding helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ....core.aggregation import BindingAggregationOp, BindingSourceKind
from ....core.country_code import CountryCodeAlpha2
from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.foreign_asset_obligation import M720AssetClassCode
from ....core.identity.tax_id import TaxIdIdentityToken
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.parsing.codes import IsoCurrencyCode
from ...currency.models import CurrencyNormalizationStatus, MonetaryAmount, NormalizedAmount
from ...foreign_assets.register import M720AssetRef
from ...foreign_assets.valuation import M720ValuationEvent
from .binding_aggregation import binding_aggregation_op
from .binding_selector_utils import (
    invariant_diagnostics,
    optional_uppercase_alpha_code,
    provider_member,
    selector_against_model,
    uppercase_alpha_code,
)
from .errors import RegistryValidationError
from .form_codes import require_form_width
from .ids import BindingId
from .schema_exports import ExportFieldDataType

if TYPE_CHECKING:
    from ...foreign_assets.record_join import Modelo720Record
    from .governed_fact_scope import GovernedFactSource
    from .schema import BindingDefinition, ModeloRevision

__all__ = [
    "AtributionMemberObservation",
    "Modelo720RowObservation",
    "Modelo720ValuedRow",
    "foreign_asset_record_order",
    "foreign_asset_row_order",
    "resolve_atribucion_binding_row_values",
    "resolve_foreign_asset_binding_row_values",
    "validate_atribucion_binding",
    "validate_foreign_asset_binding",
]


def _required_detail_record_row_field[RowFieldT](
    binding: BindingDefinition,
    row_field: RowFieldT | None,
) -> RowFieldT:
    """Return the selector row field, refusing a detail-record binding that names none."""
    if row_field is None:
        raise RegistryValidationError(f"binding {binding.id!r} fact 'row_field' requires a 'row_field' selector key")
    return row_field


def _validate_detail_record_row_field(
    binding: BindingDefinition,
    selector_fact: object,
    selector_row_field: object,
    family_label: str,
) -> None:
    """Shared op/fact invariant for the detail-record families.

    Every detail-record family declares exactly the ``row_field`` fact, defaults
    to (and requires) the ``rows`` aggregation op, and must name a ``row_field``
    selector key; the one shared check raises a family-labelled
    :class:`RegistryValidationError`.
    """
    if selector_fact != "row_field":
        raise RegistryValidationError(
            f"binding {binding.id!r} declares unsupported {family_label} fact {selector_fact!r}",
        )
    if binding_aggregation_op(binding) != BindingAggregationOp.ROWS:
        raise RegistryValidationError(f"binding {binding.id!r} fact 'row_field' requires aggregation op 'rows'")
    if selector_row_field is None:
        raise RegistryValidationError(f"binding {binding.id!r} fact 'row_field' requires a 'row_field' selector key")


# ---------------------------------------------------------------------------
# Foreign asset source bindings (modelo 720).
#
# Legal authority: RD 1065/2007 arts. 42 bis / 42 ter, Orden HAP/72/2013
# Anexo (modelo 720 diseno de registro). Threshold: 50,000 EUR per regulatory
# obligation block (already encoded as a parameter on modelo 720).
# ---------------------------------------------------------------------------


_ForeignAssetRowField = Literal[
    "asset_ref",
    "asset_class_code",
    "country_code",
    "currency_code",
    "asset_identifier",
    "valuation_amount",
    "valuation_event",
    "valuation_event_date",
    "acquisition_date",
    "identifier_scheme",
    "subclave",
    "declarant_condition",
    "titularidad_detail",
    "participation_pct",
]


class Modelo720RowObservation(BaseModel):
    """One foreign-asset lot for modelo 720, valued in the currency it is held in.

    ``asset_ref`` is the register identity the type 2 record joins on, and
    ``asset_identifier`` the official identifier kept as a cross-check.
    ``valuation_amount`` is the native amount measured at ``valuation_event``;
    its euro value exists only once a :class:`Modelo720ValuedRow` converts it.
    """

    model_config = STRICT_FROZEN_CONFIG

    source_id: str = Field(min_length=1, max_length=128)
    asset_ref: M720AssetRef
    asset_class_code: M720AssetClassCode
    country_code: CountryCodeAlpha2
    currency_code: IsoCurrencyCode
    asset_identifier: str = Field(default="", max_length=128)
    acquisition_date: date
    valuation_amount: Decimal
    valuation_event: M720ValuationEvent
    valuation_event_date: date | None = None

    _iso_code_uppercase = field_validator("country_code")(uppercase_alpha_code("ISO code"))

    @field_validator("valuation_amount")
    @classmethod
    @pydantic_validation_boundary
    def _decimal_amount(cls, value: Decimal) -> Decimal:
        if value < Decimal("0"):
            raise RegistryValidationError("foreign asset valuation must be non-negative")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _event_date_only_for_extinction(self) -> Modelo720RowObservation:
        is_extinction = self.valuation_event is M720ValuationEvent.EXTINCTION
        if is_extinction != (self.valuation_event_date is not None):
            raise RegistryValidationError("an extinction valuation, and only one, carries its extinction date")
        return self

    @property
    def native_amount(self) -> MonetaryAmount:
        """The valuation in the currency it is held in."""
        return MonetaryAmount(amount=self.valuation_amount, currency=self.currency_code)


class Modelo720ValuedRow(BaseModel):
    """A modelo 720 lot with the euro value its type 2 record declares.

    Admits only a native-euro or rate-converted valuation of the observation's
    own amount, so a missing rate can never reach a row as a figure.
    """

    model_config = STRICT_FROZEN_CONFIG

    observation: Modelo720RowObservation
    valuation: NormalizedAmount

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _valuation_converts_the_observation(self) -> Modelo720ValuedRow:
        converted = {CurrencyNormalizationStatus.NATIVE_EUR, CurrencyNormalizationStatus.NORMALIZED}
        if self.valuation.status not in converted or self.valuation.eur_amount is None:
            raise RegistryValidationError("a modelo 720 row declares only a native or converted euro valuation")
        if self.valuation.original != self.observation.native_amount:
            raise RegistryValidationError("a modelo 720 valuation converts the observation's own amount")
        return self

    @property
    def valuation_eur(self) -> Decimal:
        """The euro valuation the record declares."""
        eur_amount = self.valuation.eur_amount
        if eur_amount is None:
            raise RegistryValidationError("a modelo 720 row declares only a native or converted euro valuation")
        return eur_amount


class ForeignAssetProvider(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    kind: Literal[BindingSourceKind.FOREIGN_ASSET] = BindingSourceKind.FOREIGN_ASSET

    fact: Literal["row_field"]
    row_field: _ForeignAssetRowField | None = None
    asset_classes: tuple[str, ...] = ()
    grouping: str | None = Field(default=None, min_length=1, max_length=64)
    record: str | None = Field(default=None, min_length=1, max_length=64)
    data_type: ExportFieldDataType | None = None
    """Scalar type of the value this row field contributes to the export.

    The same fact ``BindingRowExportSelector.data_type`` carries; declared here
    so the selector model admits the key, since a source-family selector is
    validated whole against its own strict model.
    """


def _validated_foreign_asset_selector(binding: BindingDefinition) -> ForeignAssetProvider:
    try:
        selector = provider_member(binding, ForeignAssetProvider)
    except ValueError as exc:
        raise RegistryValidationError(f"binding {binding.id!r} has malformed foreign-asset selector") from exc
    _validate_detail_record_row_field(binding, selector.fact, selector.row_field, "foreign-asset")
    return selector


def validate_foreign_asset_binding(binding: BindingDefinition, *, authority: GovernedFactSource) -> list[str]:
    """Validate a foreign-asset binding at registry-build time.

    Accumulating ``list[str]`` validator: validates the selector against
    :class:`ForeignAssetProvider` and lifts the resolve-time op/fact invariant
    to build time, preserving the underlying pydantic field error.
    """
    failures = selector_against_model(binding, ForeignAssetProvider)
    if failures:
        return failures
    return invariant_diagnostics(binding, "foreign-asset", lambda b: _validated_foreign_asset_selector(b))


def _foreign_asset_binding_members(
    revision: ModeloRevision,
) -> tuple[list[tuple[BindingDefinition, ForeignAssetProvider]], set[tuple[str, ...]]]:
    """Collect foreign-asset row bindings and their declared class cohorts."""
    members: list[tuple[BindingDefinition, ForeignAssetProvider]] = []
    cohort_classes: set[tuple[str, ...]] = set()
    for binding in revision.bindings:
        if binding.source != BindingSourceKind.FOREIGN_ASSET:
            continue
        selector = _validated_foreign_asset_selector(binding)
        members.append((binding, selector))
        cohort_classes.add(tuple(sorted(selector.asset_classes)))
    return members, cohort_classes


def _resolve_foreign_asset_rows(
    members: list[tuple[BindingDefinition, ForeignAssetProvider]],
    rows: tuple[Mapping[str, Decimal | str], ...],
) -> dict[tuple[BindingId, int], Decimal | str]:
    """Project each foreign-asset row field into its binding/index coordinates."""
    resolved: dict[tuple[BindingId, int], Decimal | str] = {}
    for binding, selector in members:
        row_field = _required_detail_record_row_field(binding, selector.row_field)
        for row_index, row in enumerate(rows, start=1):
            value = row.get(row_field)
            if value is None:
                raise RegistryValidationError(
                    f"binding {binding.id!r} row_field {row_field!r} not produced for foreign-asset rows",
                )
            resolved[(binding.id, row_index)] = value
    return resolved


def resolve_foreign_asset_binding_row_values(
    revision: ModeloRevision, records: Iterable[Modelo720Record], *, authority: GovernedFactSource
) -> dict[tuple[BindingId, int], Decimal | str]:
    """Resolve row-producer foreign-asset bindings into per-row indexed values.

    Args:
        revision: The :class:`ModeloRevision` whose foreign-asset bindings are resolved.
        records: Joined type 2 records, one per lot and declared condition; row
            indexes follow the record key, never an input position.
        authority: Governed-fact authority the caller holds.
    """
    available = tuple(records)
    members, cohort_classes = _foreign_asset_binding_members(revision)
    if not members:
        return {}
    # All bindings in a cohort share the same asset_classes filter.
    sample_classes = next(iter(cohort_classes)) if cohort_classes else ()
    class_filter = set(sample_classes)
    filtered = tuple(
        record for record in available if not class_filter or record.row.observation.asset_class_code in class_filter
    )
    rows = _build_foreign_asset_rows(filtered, authority=authority)
    return _resolve_foreign_asset_rows(members, rows)


def foreign_asset_row_order(row: Modelo720ValuedRow) -> tuple[str, str, str, str, str]:
    """Return the deterministic row order of a valued modelo 720 lot."""
    obs = row.observation
    return (
        obs.country_code,
        obs.asset_class_code,
        obs.asset_identifier,
        obs.acquisition_date.isoformat(),
        obs.asset_ref,
    )


def foreign_asset_record_order(
    record: Modelo720Record, *, authority: GovernedFactSource
) -> tuple[str, str, str, str, str, str]:
    """Return the deterministic row order of a type 2 record: its lot, then the declarant condition."""
    return (*foreign_asset_row_order(record.row), record.declaration.condition.code_for(authority=authority))


def _build_foreign_asset_rows(
    records: tuple[Modelo720Record, ...], *, authority: GovernedFactSource
) -> tuple[Mapping[str, Decimal | str], ...]:
    rows: list[Mapping[str, Decimal | str]] = []
    for record in sorted(records, key=lambda record: foreign_asset_record_order(record, authority=authority)):
        row = record.row
        obs = row.observation
        declaration = record.declaration
        event_date = obs.valuation_event_date
        rows.append(
            {
                "asset_ref": obs.asset_ref,
                "asset_class_code": obs.asset_class_code,
                "country_code": obs.country_code,
                "currency_code": obs.currency_code,
                "asset_identifier": obs.asset_identifier,
                "valuation_amount": row.valuation_eur,
                "valuation_event": obs.valuation_event,
                "valuation_event_date": event_date.isoformat() if event_date is not None else "",
                "acquisition_date": obs.acquisition_date.isoformat(),
                "identifier_scheme": record.asset.identifier.scheme,
                # Position 103 is zero for a class without subclaves (I).
                "subclave": str(record.asset.subclave) if record.asset.subclave is not None else "0",
                "declarant_condition": declaration.condition.code_for(authority=authority),
                "titularidad_detail": declaration.titularidad_detail or "",
                "participation_pct": declaration.participation_pct,
            },
        )
    return tuple(rows)


# ---------------------------------------------------------------------------
# Atribuci�n member source bindings (modelo 184).
#
# Legal authority: Ley 35/2006 LIRPF arts. 87-90 (r�gimen de atribuci�n de
# rentas), Orden HFP/227/2017 Anexo (modelo 184 diseno de registro).
# ---------------------------------------------------------------------------


_AtributionRowField = Literal[
    "member_tax_id",
    "member_legal_name",
    "country_code",
    "share_percentage",
    "base_imponible_assigned",
    "clave",
    "subclave",
    "codigo_provincia",
    "miembro_a_31_diciembre",
    "dias_miembro",
    "domicilio_fiscal",
    "naturaleza_inmueble",
    "situacion_inmueble",
    "referencia_catastral",
    "clave_declarado",
    "porcentaje_titularidad_inmueble",
    "dias_arrendamiento",
    "reduccion",
    "rendimiento_neto_previo_eo",
    "rendimiento_neto_minorado_agricola_eo",
]


class AtributionMemberObservation(BaseModel):
    """One (member, clave, subclave) atribuci�n row for modelo 184.

    Every field below ``base_imponible_assigned`` is part of the clave/subclave-conditional
    fact set of the (member, clave, subclave) row shape, and is ``None`` whenever the
    declaring clave does not license it -- e.g. ``naturaleza_inmueble`` is only ever
    populated for a clave-C row. A ``None`` here is a legitimate "this field does not apply
    to this row", never a missing value.
    """

    model_config = STRICT_FROZEN_CONFIG

    source_id: str = Field(min_length=1, max_length=128)
    member_tax_id: TaxIdIdentityToken
    member_legal_name: str = Field(default="", max_length=256)
    country_code: CountryCodeAlpha2 | None = None
    """The party's country, or ``None`` when the source stated none.

    Nullable rather than defaulted to ``ES``, because these forms carry the
    NON-RESIDENT population by construction -- a perceptor on a withholding
    form is routinely foreign, and an attribution member can be -- so a
    default silently declares a foreign party Spanish on a filing surface.

    Absence propagates as an ABSENT KEY in the built row rather than as a
    value, so a binding that needs the country refuses with the shipped
    not-produced error naming itself."""
    transaction_date: date
    share_percentage: Decimal
    base_imponible_assigned: Decimal

    clave: str = Field(min_length=1, max_length=1)
    subclave: str | None = Field(default=None, min_length=1, max_length=16)
    codigo_provincia: str | None = Field(default=None, min_length=1, max_length=16)
    miembro_a_31_diciembre: str | None = Field(default=None, min_length=1, max_length=1)
    """``"X"`` when the member remained one at 31 December, else ``None``.

    A string flag rather than a bool: the dise�o's own field (position 82)
    is text, marked ``"X"`` or left blank -- never a boolean literal -- and
    this is the shape the fixed-width renderer's ``data_type = "text"``
    field expects.
    """
    dias_miembro: int | None = None
    domicilio_fiscal: str | None = Field(default=None, max_length=64)
    naturaleza_inmueble: str | None = Field(default=None, min_length=1, max_length=1)
    situacion_inmueble: str | None = Field(default=None, min_length=1, max_length=1)
    referencia_catastral: str | None = Field(default=None, max_length=32)
    clave_declarado: str | None = Field(default=None, min_length=1, max_length=1)
    porcentaje_titularidad_inmueble: Decimal | None = None
    dias_arrendamiento: int | None = None
    reduccion: Decimal | None = None
    rendimiento_neto_previo_eo: Decimal | None = None
    rendimiento_neto_minorado_agricola_eo: Decimal | None = None

    _country_code_uppercase = field_validator("country_code")(optional_uppercase_alpha_code("country_code"))

    @field_validator("share_percentage")
    @classmethod
    @pydantic_validation_boundary
    def _share_within_bounds(cls, value: Decimal) -> Decimal:
        if value < Decimal("0") or value > Decimal("100"):
            raise RegistryValidationError("share_percentage must be within [0, 100]")
        return value

    @field_validator("base_imponible_assigned")
    @classmethod
    @pydantic_validation_boundary
    def _decimal_amount(cls, value: Decimal) -> Decimal:
        return value

    @field_validator("subclave")
    @classmethod
    @pydantic_validation_boundary
    def _subclave_has_the_declared_width(cls, value: str | None) -> str | None:
        return require_form_width(value, "m184.row.subclave_digits")

    @field_validator("codigo_provincia")
    @classmethod
    @pydantic_validation_boundary
    def _provincia_has_the_declared_width(cls, value: str | None) -> str | None:
        return require_form_width(value, "m184.row.provincia_digits")


class AtribucionMemberProvider(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    kind: Literal[BindingSourceKind.ATRIBUCION_MEMBER] = BindingSourceKind.ATRIBUCION_MEMBER

    fact: Literal["row_field"]
    row_field: _AtributionRowField | None = None
    grouping: str | None = Field(default=None, min_length=1, max_length=64)
    record: str | None = Field(default=None, min_length=1, max_length=64)
    data_type: ExportFieldDataType | None = None
    """Scalar type of the value this row field contributes to the export.

    The same fact ``BindingRowExportSelector.data_type`` carries; declared here
    so the selector model admits the key, since a source-family selector is
    validated whole against its own strict model.
    """


def _validated_atribucion_selector(binding: BindingDefinition) -> AtribucionMemberProvider:
    try:
        selector = provider_member(binding, AtribucionMemberProvider)
    except ValueError as exc:
        raise RegistryValidationError(f"binding {binding.id!r} has malformed atribucion selector") from exc
    _validate_detail_record_row_field(binding, selector.fact, selector.row_field, "atribucion")
    return selector


def validate_atribucion_binding(binding: BindingDefinition, *, authority: GovernedFactSource) -> list[str]:
    """Validate an atribuci�n-member binding at registry-build time.

    Accumulating ``list[str]`` validator: validates the selector against
    :class:`AtribucionMemberProvider` and lifts the resolve-time op/fact invariant to
    build time, preserving the underlying pydantic field error.
    """
    failures = selector_against_model(binding, AtribucionMemberProvider)
    if failures:
        return failures
    return invariant_diagnostics(binding, "atribucion", lambda b: _validated_atribucion_selector(b))


def resolve_atribucion_binding_row_values(
    revision: ModeloRevision,
    observations: Iterable[AtributionMemberObservation],
) -> dict[tuple[BindingId, int], Decimal | str | int | bool]:
    """Resolve row-producer atribucion bindings into per-row indexed values.

    Args:
        revision: The :class:`ModeloRevision` whose atribucion bindings are resolved.
        observations: Attribution member observations to group into rows.
    """
    available = tuple(observations)
    members: list[tuple[BindingDefinition, AtribucionMemberProvider]] = []
    for binding in revision.bindings:
        if binding.source != BindingSourceKind.ATRIBUCION_MEMBER:
            continue
        selector = _validated_atribucion_selector(binding)
        members.append((binding, selector))
    if not members:
        return {}
    rows = tuple(
        {
            "member_tax_id": obs.member_tax_id,
            "member_legal_name": obs.member_legal_name,
            "country_code": obs.country_code,
            "share_percentage": obs.share_percentage,
            "base_imponible_assigned": obs.base_imponible_assigned,
            "clave": obs.clave,
            "subclave": obs.subclave,
            "codigo_provincia": obs.codigo_provincia,
            "miembro_a_31_diciembre": obs.miembro_a_31_diciembre,
            "dias_miembro": obs.dias_miembro,
            "domicilio_fiscal": obs.domicilio_fiscal,
            "naturaleza_inmueble": obs.naturaleza_inmueble,
            "situacion_inmueble": obs.situacion_inmueble,
            "referencia_catastral": obs.referencia_catastral,
            "clave_declarado": obs.clave_declarado,
            "porcentaje_titularidad_inmueble": obs.porcentaje_titularidad_inmueble,
            "dias_arrendamiento": obs.dias_arrendamiento,
            "reduccion": obs.reduccion,
            "rendimiento_neto_previo_eo": obs.rendimiento_neto_previo_eo,
            "rendimiento_neto_minorado_agricola_eo": obs.rendimiento_neto_minorado_agricola_eo,
        }
        for obs in sorted(available, key=lambda o: (o.country_code, o.member_tax_id))
    )
    resolved: dict[tuple[BindingId, int], Decimal | str | int | bool] = {}
    for binding, selector in members:
        row_field = _required_detail_record_row_field(binding, selector.row_field)
        for row_index, row in enumerate(rows, start=1):
            if row_field not in row:
                raise RegistryValidationError(
                    f"binding {binding.id!r} row_field {row_field!r} not produced for atribucion rows",
                )
            value = row[row_field]
            # A clave/subclave-conditional field is legitimately absent for a
            # row whose declared clave does not license it (e.g.
            # naturaleza_inmueble on a clave-D row) -- not a "not produced"
            # authoring defect, so it is skipped rather than refused.
            if value is None:
                continue
            resolved[(binding.id, row_index)] = value
    return resolved


AtribucionMemberProvider = AtribucionMemberProvider
ForeignAssetProvider = ForeignAssetProvider
