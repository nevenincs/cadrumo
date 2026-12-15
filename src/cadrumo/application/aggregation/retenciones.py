"""Pure aggregation primitives for the retenciones modelo family.

This module groups typed :class:`RetencionObservation` rows into stable
per-perceptor rollups and totals for Modelos 111, 115, 123, 180, 190, and 193.
Observations must carry canonical source kinds from
:class:`~core.aggregation.BindingSourceKind`; bare ``invoice`` provenance
is rejected in favour of ``payable_invoice`` or ``collectible_invoice``.

The live calculation mesh uses these primitives through
:class:`~.modelo_bindings_retenciones.RetencionesAggregationSourceResolver` for the
Modelo 180/193 distinct-NIF perceptor count. Modelo 190's distinct
perceptor/clave/subclave percepciones count is intentionally handled by
:class:`~.withholding_source.WithholdingSourceResolver`, not by this rollup
family.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar, Literal, Self

from pydantic import BaseModel, Field, InstanceOf, NonNegativeInt, field_validator, model_validator

from ...core.aggregation import (
    COUNTERPART_SOURCE_KIND_ORDER,
    COUNTERPART_SOURCE_KINDS,
    BindingSourceKind,
    RetencionScheme,
    WorkIncomeRetencionTreatment,
)
from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.filing_year import FourDigitYear
from ...core.identity.tax_id import TaxIdIdentityToken
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.dates import IsoDateString
from ...core.period import Period
from ...core.spanish_postcode import SPANISH_MUNICIPALITY_CODE_PATTERN, SpanishPostcode, SpanishProvinceCode
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ...domain.calculations.registry.form_codes import form_for_role, require_form_fit_for, resolve_form_codes
from ...domain.calculations.registry.governed_fact_boundary import create_governed_model, require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ...domain.calculations.registry.schema_base import DateAxis
from ...domain.calculations.registry.withholding_bindings import WithholdingObservation
from .grouping import assert_rollup_totals_match, filter_observations_for_modelo, group_and_collect_names
from .withholding_recognition import WithholdingDatedEvent


def _retenciones_source_kind(value: object) -> BindingSourceKind:
    if isinstance(value, BindingSourceKind):
        source_kind = value
    elif isinstance(value, str):
        try:
            source_kind = BindingSourceKind(value)
        except ValueError as exc:
            raise ValueError(f"retenciones source_kind {value!r} is not a BindingSourceKind") from exc
    else:
        raise ValueError("retenciones source_kind must be a BindingSourceKind or source-kind string")
    if source_kind not in COUNTERPART_SOURCE_KINDS:
        allowed = ", ".join(COUNTERPART_SOURCE_KIND_ORDER)
        raise ValueError(f"retenciones source_kind {source_kind.value!r} is unsupported; use one of {allowed}")
    return source_kind


class Modelo180StructuredAddress(BaseModel):
    """Official property-address alternative used without a cadastral reference."""

    model_config = STRICT_FROZEN_CONFIG

    province_code: SpanishProvinceCode
    municipality_code: str = Field(pattern=SPANISH_MUNICIPALITY_CODE_PATTERN)
    municipality: str = Field(min_length=1, max_length=64)
    locality: str = Field(min_length=1, max_length=64)
    postal_code: SpanishPostcode
    street_type: str = Field(min_length=1, max_length=64)
    street_name: str = Field(min_length=1, max_length=64)
    number_type: str = Field(min_length=1, max_length=64)
    house_number: str = Field(min_length=1, max_length=64)
    number_qualifier: str = Field(default="", max_length=64)
    block: str = Field(default="", max_length=64)
    portal: str = Field(default="", max_length=64)
    staircase: str = Field(default="", max_length=64)
    floor: str = Field(default="", max_length=64)
    door: str = Field(default="", max_length=64)
    complement: str = Field(default="", max_length=64)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _municipality_lies_in_the_province(self) -> Modelo180StructuredAddress:
        if not self.municipality_code.startswith(self.province_code):
            raise CoreValidationError("the municipality code must start with the province code")
        return self

    _FORM_FIT_FIELDS: ClassVar[tuple[str, ...]] = (
        "municipality",
        "locality",
        "street_type",
        "street_name",
        "number_type",
        "house_number",
        "number_qualifier",
        "block",
        "portal",
        "staircase",
        "floor",
        "door",
        "complement",
    )

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate form-coded address field widths against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo180StructuredAddress")
        for field_name in self._FORM_FIT_FIELDS:
            require_form_fit_for(getattr(self, field_name), f"m180.address.{field_name}", authority=selected)
        return self


_M180_FORM_CODES_FACT = "modelo-180-perceptor-form-codes"


def _modelo180_sign(taxable_base: Decimal) -> Literal["positive", "reimbursement"]:
    return "reimbursement" if taxable_base < 0 else "positive"


def _require_m180_percentage(value: Decimal, *, authority: GovernedFactSource) -> Decimal:
    """Refuse a percentage above the maximum the Modelo 180 record design can carry."""
    codes = resolve_form_codes(_M180_FORM_CODES_FACT, authority=authority)
    if value > Decimal(codes.code("withholding_percentage.maximum")):
        raise ValueError("withholding percentage exceeds the Modelo 180 record design")
    return value


class Modelo180PropertyEvidence(BaseModel):
    """One allocation's explicit property and annual-recipient evidence.

    ``withholding_percentage`` is supplied evidence, not a quotient inferred
    from rounded base and withholding amounts.  The Modelo 180 record design
    requires the last percentage applied in the year when a property row has
    more than one percentage; :func:`aggregate_retenciones_180` selects that
    value from the latest accrued observation.
    """

    model_config = STRICT_FROZEN_CONFIG

    property_key: str = Field(min_length=1, max_length=128)
    situation: str = Field(min_length=1)
    cadastral_reference: str | None = Field(default=None, min_length=1, max_length=32)
    address: Modelo180StructuredAddress
    recipient_province_code: SpanishProvinceCode
    modality: str = Field(min_length=1)
    accrual_year: FourDigitYear
    withholding_percentage: Decimal = Field(ge=Decimal("0"), decimal_places=2)
    representative_nif: TaxIdIdentityToken | None = Field(default=None, min_length=1, max_length=16)

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate situation, modality, cadastral reference, and percentage against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo180PropertyEvidence")
        codes = resolve_form_codes(_M180_FORM_CODES_FACT, authority=selected)
        if self.situation not in codes.codes("situation.codes"):
            raise ValueError("situation is not a code the Modelo 180 record design declares")
        if self.modality not in codes.codes("modality.codes"):
            raise ValueError("modality is not a code the Modelo 180 record design declares")
        _require_m180_percentage(self.withholding_percentage, authority=selected)
        if self.situation in codes.codes("situation.with_cadastral_reference"):
            if self.cadastral_reference is None:
                raise ValueError("this situation requires a cadastral reference")
        elif self.cadastral_reference is not None:
            raise ValueError("this situation requires no cadastral reference and a structured address")
        return self

    @property
    def identity(self) -> str:
        """Return the accepted property identity, without recipient/grouping axes."""
        if self.cadastral_reference is not None:
            return f"{self.situation}:cadastral:{self.cadastral_reference.upper()}"
        return f"{self.situation}:local:{self.property_key}"


class Modelo193NonpaymentCause(StrEnum):
    """The one authority-grounded unpaid capital cause in the scoped 2025 slice."""

    HOLDER_NOT_PRESENTED_FOR_COLLECTION = "holder_not_presented_for_collection"


class Modelo193PendingPaymentEvidence(BaseModel):
    """Actual-recipient evidence for the narrow Modelo 193 pending-payment sequence.

    The 2025 record design permits the ``PENDIENTE`` treatment only for keys
    A, B and D when the holder did not present for collection.  It deliberately
    retains the actual recipient detail here: the recognition-year materializer
    substitutes the prescribed pending values, while a later settlement can
    emit the actual recipient without asking the caller to re-enter it.
    """

    model_config = STRICT_FROZEN_CONFIG

    perception_key: str = Field(min_length=1)
    nonpayment_cause: Modelo193NonpaymentCause
    actual_recipient_detail: WithholdingObservation

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate ``perception_key`` against the Modelo 190/193 withholding catalogue."""
        selected = require_explicit_authority(authority, subject="Modelo193PendingPaymentEvidence")
        catalogue = resolve_form_codes("modelo-190-193-withholding-binding-catalogue", authority=selected)
        if self.perception_key not in catalogue.codes("identification_block_claves"):
            raise ValueError("this perception key has no pending-payment treatment in the record design")
        return self

    @model_validator(mode="after")
    def _is_a_supported_unpaid_perception(self) -> Modelo193PendingPaymentEvidence:
        detail = self.actual_recipient_detail
        if detail.clave.value != self.perception_key:
            raise ValueError("Modelo 193 perception key must match actual-recipient annual detail")
        if detail.pendiente_flag is not None:
            raise ValueError("Modelo 193 pending flag is derived by materialization")
        if detail.accrual_year is not None:
            raise ValueError("Modelo 193 accrual year is derived by materialization")
        return self


class Modelo193CapitalDetail(BaseModel):
    """Persisted capital disclosure evidence coupled to one active allocation.

    ``settlement_event`` is copied only from the typed recognition evidence by
    the producer.  It is therefore a correction-safe fact of the allocation,
    not a caller-authored annual phase or an independently writable store.
    """

    model_config = STRICT_FROZEN_CONFIG

    pending_payment: Modelo193PendingPaymentEvidence
    recognition_event_id: str = Field(min_length=1, max_length=128)
    settlement_event: WithholdingDatedEvent | None = None


class RetencionObservation(BaseModel):
    """One typed observation feeding a retenciones aggregator.

    The source ledger transaction (``source_object_id``) is referenced
    by its canonical source kind ``ledger_transaction``. Bare
    ``invoice`` source bindings are forbidden at the registry domain
    layer; observations originating from invoice records carry one of
    ``payable_invoice`` / ``collectible_invoice`` instead.

    ``perceptor_nif`` is normalised to its canonical identity token on
    construction, so the identity this aggregator groups by is the identity
    the encrypted per-perceptor store keys by. Holding the raw declaration
    here split the two: the repository trimmed and uppercased the NIF before
    hashing it into the object key, so two canonically-equal declarations
    produced two rollups and two perceptors in the count while sharing one
    stored row -- the later write overwriting the earlier evidence for a
    perceptor the declaration still counts twice.

    ``accrued_on`` is admitted by the canonical date authority. A ten-character
    length bound is not a date check: ``2026-99-99`` and ``2026-02-30`` both
    satisfy it, and the aggregators then summed and counted a row whose accrual
    date does not exist, with the encrypted store persisting it as declared
    evidence.
    """

    model_config = STRICT_FROZEN_CONFIG

    source_kind: BindingSourceKind
    source_object_id: str = Field(min_length=1)
    perceptor_nif: TaxIdIdentityToken = Field(min_length=1, max_length=16)
    perceptor_name: str = Field(default="", max_length=256)
    scheme: RetencionScheme
    taxable_base: Decimal = Field(ge=Decimal("0"))
    retencion_amount: Decimal = Field(ge=Decimal("0"))
    accrued_on: IsoDateString
    modelo_180_property: Modelo180PropertyEvidence | None = None
    modelo_193_capital: Modelo193CapitalDetail | None = None

    @model_validator(mode="after")
    def _annual_detail_belongs_to_one_supported_family(self) -> RetencionObservation:
        if self.modelo_180_property is not None and self.modelo_193_capital is not None:
            raise ValueError("a retención allocation cannot carry both Modelo 180 and Modelo 193 annual detail")
        return self

    @field_validator("source_kind", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _source_kind_is_canonical(cls, value: object) -> BindingSourceKind:
        return _retenciones_source_kind(value)


class RetencionPerceptorRollup(BaseModel):
    """One row in the aggregation: a perceptor's totals across schemes."""

    model_config = STRICT_FROZEN_CONFIG

    source_kind: BindingSourceKind
    perceptor_nif: TaxIdIdentityToken = Field(min_length=1, max_length=16)
    perceptor_name: str = Field(default="", max_length=256)
    scheme: RetencionScheme
    observations_count: NonNegativeInt
    total_taxable_base: Decimal = Field(ge=Decimal("0"))
    total_retencion: Decimal = Field(ge=Decimal("0"))

    @field_validator("source_kind", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _source_kind_is_canonical(cls, value: object) -> BindingSourceKind:
        return _retenciones_source_kind(value)


class Modelo180Type2Row(BaseModel):
    """Canonical emitted-row identity and amounts for one Modelo 180 type-2 record."""

    model_config = STRICT_FROZEN_CONFIG

    filing_year: int
    perceptor_nif: TaxIdIdentityToken
    perceptor_name: str
    property_detail: Modelo180PropertyEvidence
    observations_count: NonNegativeInt
    taxable_base: Decimal
    retencion_amount: Decimal = Field(ge=Decimal("0"))
    withholding_percentage: Decimal = Field(ge=Decimal("0"), decimal_places=2)

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate ``withholding_percentage`` against the Modelo 180 record design."""
        selected = require_explicit_authority(authority, subject="Modelo180Type2Row")
        _require_m180_percentage(self.withholding_percentage, authority=selected)
        return self

    @property
    def sign(self) -> Literal["positive", "reimbursement"]:
        """Return the sign axis required for reimbursement separation."""
        return _modelo180_sign(self.taxable_base)


class RetencionesAggregation(BaseModel):
    """Aggregate output for a retenciones modelo + period.

    The output is content-addressable: identical input observations
    in any order produce the same rollup tuple (sorted by perceptor +
    scheme) and the same totals.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1)
    period: InstanceOf[Period]
    rollups: tuple[RetencionPerceptorRollup, ...] = Field(default_factory=tuple)
    total_perceptors: NonNegativeInt
    total_taxable_base: Decimal = Field(ge=Decimal("0"))
    total_retencion: Decimal = Field(ge=Decimal("0"))
    type2_rows: tuple[Modelo180Type2Row, ...] = ()
    type2_record_count: NonNegativeInt = 0

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _totals_match_rollups(self) -> RetencionesAggregation:
        _validate_rollup_totals(self)
        _validate_perceptor_count(self)
        _validate_type2_record_count(self)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate Modelo 180 type-2 row ownership against ``authority``."""
        selected = require_explicit_authority(authority, subject="RetencionesAggregation")
        _validate_type2_rows_match_modelo(self, authority=selected)
        return self


def _validate_rollup_totals(aggregation: RetencionesAggregation) -> None:
    assert_rollup_totals_match(
        aggregation.rollups,
        checks=(
            ("total_taxable_base", aggregation.total_taxable_base, lambda row: row.total_taxable_base),
            ("total_retencion", aggregation.total_retencion, lambda row: row.total_retencion),
        ),
    )


def _validate_perceptor_count(aggregation: RetencionesAggregation) -> None:
    unique_perceptors = {row.perceptor_nif for row in aggregation.rollups}
    if len(unique_perceptors) != aggregation.total_perceptors:
        raise ValueError(
            f"total_perceptors {aggregation.total_perceptors} does not match "
            f"distinct perceptor NIFs {len(unique_perceptors)}",
        )


def _validate_type2_record_count(aggregation: RetencionesAggregation) -> None:
    if aggregation.type2_record_count != len(aggregation.type2_rows):
        raise ValueError("type2_record_count must equal the canonical emitted row count")


def _validate_type2_rows_match_modelo(
    aggregation: RetencionesAggregation,
    *,
    authority: GovernedFactSource,
) -> None:
    lease_annual = form_for_role("withholding.lease_annual", authority=authority)
    if aggregation.modelo != lease_annual and aggregation.type2_rows:
        raise ValueError("Modelo 180 type-2 rows cannot belong to another modelo")
    if aggregation.modelo != lease_annual or not aggregation.type2_rows:
        return
    if sum((row.taxable_base for row in aggregation.type2_rows), Decimal("0")) != aggregation.total_taxable_base:
        raise ValueError("Modelo 180 type-2 bases must reconcile with the declaration total")
    if sum((row.retencion_amount for row in aggregation.type2_rows), Decimal("0")) != aggregation.total_retencion:
        raise ValueError("Modelo 180 type-2 withholdings must reconcile with the declaration total")


@dataclass(frozen=True, slots=True)
class _RetencionesRegistryCatalogue:
    """Generic projection of the selected withholding scheme declarations."""

    model_schemes: Mapping[str, frozenset[RetencionScheme]]


def _resolved_withholding_scheme_fact(
    effective_date: date,
    *,
    authority: GovernedFactSource | None = None,
) -> ResolvedMappingFact:
    """Resolve the dated withholding-scheme mapping without a Python fallback.

    An explicit authority wins; otherwise the generation-pinned scope of the
    enclosing operation is used, exactly as the retención rate facts resolve.
    With neither there is no authority to answer and the resolution refuses.
    """
    authority = require_governed_fact_authority(authority, subject="withholding-scheme resolution")
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id="m111-m115-m123-withholding-scheme-catalogue",
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=effective_date,
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise TypeError("withholding scheme declarations must resolve as a mapping fact")
    return resolved


def registry_work_income_retencion_treatments(
    effective_date: date,
    *,
    authority: GovernedFactSource | None = None,
) -> Mapping[RetencionScheme, WorkIncomeRetencionTreatment]:
    """Resolve work-income treatment declarations from the dated fact mapping."""
    resolved = _resolved_withholding_scheme_fact(effective_date, authority=authority)
    scheme_tokens, treatment_values = _work_income_declarations(resolved)
    if len(treatment_values) != 1:
        raise ValueError("withholding scheme catalogue must declare exactly one work-income treatment mapping")
    treatments = _parse_work_income_treatments(treatment_values[0], scheme_tokens)
    _require_fixed_and_variable_treatments(treatments)
    return treatments


def _work_income_declarations(resolved: ResolvedMappingFact) -> tuple[set[RetencionScheme], list[str]]:
    scheme_tokens: set[RetencionScheme] = set()
    treatment_values: list[str] = []
    for entry in resolved.payload.entries:
        if not isinstance(entry.key, str) or not isinstance(entry.value, str):
            raise TypeError("withholding scheme mapping entries must be string-to-string")
        if entry.key.endswith(".schemes"):
            scheme_tokens.update(RetencionScheme(token.strip()) for token in entry.value.split(",") if token.strip())
        elif entry.key == "retencion.work_income.treatment":
            treatment_values.append(entry.value)

    return scheme_tokens, treatment_values


def _parse_work_income_treatments(
    declaration_text: str, scheme_tokens: set[RetencionScheme]
) -> dict[RetencionScheme, WorkIncomeRetencionTreatment]:
    treatments: dict[RetencionScheme, WorkIncomeRetencionTreatment] = {}
    for declaration in (token.strip() for token in declaration_text.split(",") if token.strip()):
        _add_work_income_treatment(declaration, scheme_tokens=scheme_tokens, treatments=treatments)
    if not treatments:
        raise ValueError("work-income treatment mapping is empty")
    return treatments


def _add_work_income_treatment(
    declaration: str,
    *,
    scheme_tokens: set[RetencionScheme],
    treatments: dict[RetencionScheme, WorkIncomeRetencionTreatment],
) -> None:
    scheme_token, separator, fixed_flag = declaration.partition("=")
    scheme_token = scheme_token.strip()
    fixed_flag = fixed_flag.strip()
    if not separator or not scheme_token or fixed_flag not in {"true", "false"}:
        raise ValueError(f"malformed work-income treatment declaration {declaration!r}")
    scheme = RetencionScheme(scheme_token)
    if scheme not in scheme_tokens:
        raise ValueError(f"work-income treatment names undeclared scheme {scheme.value!r}")
    if scheme in treatments:
        raise ValueError(f"duplicate work-income treatment declaration for {scheme.value!r}")
    treatments[scheme] = WorkIncomeRetencionTreatment(scheme=scheme, is_fixed_rate=fixed_flag == "true")


def _require_fixed_and_variable_treatments(
    treatments: Mapping[RetencionScheme, WorkIncomeRetencionTreatment],
) -> None:
    if not any(treatment.is_fixed_rate for treatment in treatments.values()) or not any(
        not treatment.is_fixed_rate for treatment in treatments.values()
    ):
        raise ValueError("work-income treatment mapping must include fixed and non-fixed declarations")


# Selected withholding schemes come from the pinned revision and dated mapping fact.
def _registry_retenciones_catalogue(
    period: Period,
    *,
    modelo: str,
    operation: PinnedAuthorityOperation,
) -> _RetencionesRegistryCatalogue:
    """Resolve the selected modelo's scheme catalogue without a Python fallback."""
    operation.revision_for_context(
        modelo,
        filing_year=period.filing_year,
        period=period.registry_token,
        on=period.end_date,
    )
    resolved = _resolved_withholding_scheme_fact(period.end_date, authority=operation)
    model_schemes: dict[str, frozenset[RetencionScheme]] = {}
    prefix = "modelo."
    suffix = ".schemes"
    for entry in resolved.payload.entries:
        if not isinstance(entry.key, str) or not isinstance(entry.value, str):
            raise TypeError("withholding scheme mapping entries must be string-to-string")
        if not entry.key.startswith(prefix) or not entry.key.endswith(suffix):
            continue
        model_id, schemes = _parse_model_scheme_declaration(
            entry.key, entry.value, existing_model_ids=model_schemes.keys()
        )
        model_schemes[model_id] = schemes
    if modelo not in model_schemes:
        raise ValueError(f"withholding scheme catalogue has no declaration for modelo {modelo!r}")
    return _RetencionesRegistryCatalogue(model_schemes=model_schemes)


def _parse_model_scheme_declaration(
    key: str, value: str, *, existing_model_ids: Iterable[str]
) -> tuple[str, frozenset[RetencionScheme]]:
    model_id = key[len("modelo.") : -len(".schemes")].strip()
    if not model_id or model_id in existing_model_ids:
        raise ValueError(f"duplicate or empty withholding scheme declaration key {key!r}")
    tokens = tuple(token.strip() for token in value.split(",") if token.strip())
    if not tokens:
        raise ValueError(f"withholding scheme declaration {key!r} is empty")
    try:
        schemes = frozenset(RetencionScheme(token) for token in tokens)
    except ValueError as exc:
        raise ValueError(f"withholding scheme declaration {key!r} contains an unknown scheme") from exc
    if len(schemes) != len(tokens):
        raise ValueError(f"withholding scheme declaration {key!r} contains duplicate schemes")
    return model_id, schemes


def _aggregate_for_modelo(
    observations: tuple[RetencionObservation, ...],
    *,
    modelo: str,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Shared per-modelo aggregation using the selected registry catalogue."""
    registry_catalogue = _registry_retenciones_catalogue(period, modelo=modelo, operation=operation)
    filtered = filter_observations_for_modelo(
        observations,
        modelo=modelo,
        catalogue=registry_catalogue.model_schemes,
        attribute_fn=lambda obs: obs.scheme,
        aggregator_label="retenciones aggregator",
    )
    grouped, perceptor_names = group_and_collect_names(
        filtered,
        group_key_fn=lambda obs: (obs.source_kind, obs.perceptor_nif, obs.scheme),
        identity_key_fn=lambda obs: (obs.source_kind, obs.perceptor_nif),
        name_fn=lambda obs: obs.perceptor_name,
    )
    rollups: list[RetencionPerceptorRollup] = []
    for (source_kind, nif, scheme), group in sorted(
        grouped.items(),
        key=lambda kv: (kv[0][0], kv[0][1], kv[0][2].value),
    ):
        total_base = sum((g.taxable_base for g in group), Decimal("0"))
        total_ret = sum((g.retencion_amount for g in group), Decimal("0"))
        rollups.append(
            RetencionPerceptorRollup(
                source_kind=source_kind,
                perceptor_nif=nif,
                perceptor_name=perceptor_names.get((source_kind, nif), ""),
                scheme=scheme,
                observations_count=len(group),
                total_taxable_base=total_base,
                total_retencion=total_ret,
            ),
        )
    perceptors = {row.perceptor_nif for row in rollups}
    return create_governed_model(
        RetencionesAggregation,
        authority=operation,
        modelo=modelo,
        period=period,
        rollups=tuple(rollups),
        total_perceptors=len(perceptors),
        total_taxable_base=sum((row.total_taxable_base for row in rollups), Decimal("0")),
        total_retencion=sum((row.total_retencion for row in rollups), Decimal("0")),
    )


def aggregate_retenciones_111(
    observations: tuple[RetencionObservation, ...],
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Aggregate per (perceptor_nif, scheme) into a Modelo 111 payload.

    Pure function: identical observation input + period yields identical
    output. Rollups are sorted by (perceptor_nif, scheme.value) so two
    equal aggregations serialise to identical bytes.

    Returns a :class:`RetencionesAggregation`.
    """
    return _aggregate_for_modelo(observations, modelo=Modelo("111").value, period=period, operation=operation)


def aggregate_retenciones_115(
    observations: tuple[RetencionObservation, ...],
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Aggregate Modelo 115 (retenciones sobre arrendamiento urbano).

    Only the schemes declared for this modelo by the registry are in scope.

    Returns a :class:`RetencionesAggregation` with per-perceptor rollups
    and grand totals for Modelo 115.
    """
    return _aggregate_for_modelo(observations, modelo=Modelo("115").value, period=period, operation=operation)


def aggregate_retenciones_123(
    observations: tuple[RetencionObservation, ...],
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Aggregate Modelo 123 retenciones into a :class:`RetencionesAggregation`.

    Covers the capital-income schemes selected by the registry.
    """
    return _aggregate_for_modelo(observations, modelo=Modelo("123").value, period=period, operation=operation)


def aggregate_retenciones_180(
    observations: tuple[RetencionObservation, ...],
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Aggregate Modelo 180 (resumen anual de retenciones sobre arrendamiento urbano).

    Shares the selected scheme catalogue with the corresponding quarterly
    model; the difference is the period scope (full year vs quarter) which the
    caller supplies. Callers should pass an annual period string
    (e.g. ``"2025"``) and feed in the union of the year's 115
    observations.

    Returns a :class:`RetencionesAggregation`.
    """
    aggregation = _aggregate_for_modelo(
        observations,
        modelo=Modelo("180").value,
        period=period,
        operation=operation,
    )
    filtered = _filtered_modelo180_observations(observations, period=period, operation=operation)
    type2_rows = _modelo180_type2_rows(filtered, filing_year=period.filing_year)
    return create_governed_model(
        RetencionesAggregation,
        authority=operation,
        modelo=aggregation.modelo,
        period=aggregation.period,
        rollups=aggregation.rollups,
        total_perceptors=aggregation.total_perceptors,
        total_taxable_base=aggregation.total_taxable_base,
        total_retencion=aggregation.total_retencion,
        type2_rows=tuple(type2_rows),
        type2_record_count=len(type2_rows),
    )


def _filtered_modelo180_observations(
    observations: tuple[RetencionObservation, ...], *, period: Period, operation: PinnedAuthorityOperation
) -> tuple[RetencionObservation, ...]:
    filtered = filter_observations_for_modelo(
        observations,
        modelo=Modelo("180").value,
        catalogue=_registry_retenciones_catalogue(
            period,
            modelo=Modelo("180").value,
            operation=operation,
        ).model_schemes,
        attribute_fn=lambda obs: obs.scheme,
        aggregator_label="Modelo 180 annual materializer",
    )
    if any(row.modelo_180_property is None for row in filtered):
        raise ValueError("Modelo 180 annual detail is incomplete")
    return filtered


def _modelo180_type2_rows(
    observations: tuple[RetencionObservation, ...], *, filing_year: int
) -> list[Modelo180Type2Row]:
    grouped: dict[tuple[object, ...], list[RetencionObservation]] = {}
    for row in observations:
        detail = row.modelo_180_property
        if detail is None:
            raise AssertionError("complete Modelo 180 detail must be present")
        key = _modelo180_type2_group_key(row, detail, filing_year=filing_year)
        grouped.setdefault(key, []).append(row)
    return [
        _modelo180_group_row(members, filing_year=filing_year)
        for _key, members in sorted(grouped.items(), key=lambda item: tuple(str(value) for value in item[0]))
    ]


def _modelo180_type2_group_key(
    row: RetencionObservation, detail: Modelo180PropertyEvidence, *, filing_year: int
) -> tuple[object, ...]:
    sign = _modelo180_sign(row.taxable_base)
    return filing_year, row.perceptor_nif, detail.modality, detail.accrual_year, detail.identity, sign


def _modelo180_group_row(members: list[RetencionObservation], *, filing_year: int) -> Modelo180Type2Row:
    detail = members[0].modelo_180_property
    if detail is None:
        raise AssertionError("complete Modelo 180 detail must be present")
    _require_matching_property_evidence(members, detail)
    names = {member.perceptor_name for member in members if member.perceptor_name}
    if len(names) > 1:
        raise ValueError("Modelo 180 recipient detail conflicts within one emitted row")
    latest_percentages = _latest_modelo180_percentages(members)
    return Modelo180Type2Row(
        filing_year=filing_year,
        perceptor_nif=members[0].perceptor_nif,
        perceptor_name=next(iter(names), ""),
        property_detail=detail,
        observations_count=len(members),
        taxable_base=sum((member.taxable_base for member in members), Decimal("0")),
        retencion_amount=sum((member.retencion_amount for member in members), Decimal("0")),
        withholding_percentage=next(iter(latest_percentages)),
    )


def _require_matching_property_evidence(members: list[RetencionObservation], detail: Modelo180PropertyEvidence) -> None:
    # Percentage is evidence for the individual observation, not part of the
    # official emitted-row identity. The last applied rate is selected below;
    # every other detail value must match across the grouped observations.
    identity = detail.model_dump(exclude={"withholding_percentage"})
    if any(
        member.modelo_180_property is None
        or member.modelo_180_property.model_dump(exclude={"withholding_percentage"}) != identity
        for member in members[1:]
    ):
        raise ValueError("Modelo 180 property detail conflicts within one emitted row")


def _latest_modelo180_percentages(members: list[RetencionObservation]) -> set[Decimal]:
    latest_accrued_on = max(member.accrued_on for member in members)
    percentages = {
        member.modelo_180_property.withholding_percentage
        for member in members
        if member.accrued_on == latest_accrued_on and member.modelo_180_property is not None
    }
    if len(percentages) != 1:
        raise ValueError("Modelo 180 last-applied withholding percentage is ambiguous")
    return percentages


def aggregate_retenciones_190(
    observations: tuple[RetencionObservation, ...],
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Aggregate Modelo 190 (resumen anual de retenciones IRPF de Modelo 111).

    Shares the selected quarterly scheme catalogue widened over the annual period.

    Returns a :class:`RetencionesAggregation` with per-perceptor rollups
    and grand totals for the annual summary.
    """
    return _aggregate_for_modelo(observations, modelo=Modelo("190").value, period=period, operation=operation)


def aggregate_retenciones_193(
    observations: tuple[RetencionObservation, ...],
    *,
    period: Period,
    operation: PinnedAuthorityOperation,
) -> RetencionesAggregation:
    """Aggregate Modelo 193 retenciones into a :class:`RetencionesAggregation`.

    Resumen anual de retenciones sobre capital mobiliario.
    Shares the 123 scheme catalogue.
    """
    return _aggregate_for_modelo(observations, modelo=Modelo("193").value, period=period, operation=operation)


__all__ = [
    "Modelo180PropertyEvidence",
    "Modelo180StructuredAddress",
    "Modelo180Type2Row",
    "Modelo193CapitalDetail",
    "Modelo193NonpaymentCause",
    "Modelo193PendingPaymentEvidence",
    "RetencionObservation",
    "RetencionPerceptorRollup",
    "RetencionesAggregation",
    "aggregate_retenciones_111",
    "aggregate_retenciones_115",
    "aggregate_retenciones_123",
    "aggregate_retenciones_180",
    "aggregate_retenciones_190",
    "aggregate_retenciones_193",
]
