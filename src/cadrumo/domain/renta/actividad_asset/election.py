"""The amortization election an immutable activity-asset revision carries.

An election names the direct-estimation modality, the statutory table class
and the depreciation method together with the facts that method needs.  It is
an asset fact: changing it appends a superseding revision whose admissibility
the schedule judges against the claims recorded under earlier elections.
Legal bounds (admission, coefficient ranges, windows, thresholds) are not
decided here; the registry resolver validates the election against published
authority.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from functools import cached_property
from types import MappingProxyType
from typing import Annotated, Final, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from ....core.errors.hierarchy import pydantic_validation_boundary
from ....core.filing_year import FilingYear
from ....core.hashing import content_hash_hex
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.money.rounding import round_to_cents
from .errors import ActividadAssetValidationError, raise_combined
from .fact_leaves import Amount, ClassKey, Share
from .identity_cache import CachedIdentityModel

ElectionReference = Annotated[str, Field(min_length=1, max_length=256)]
"""Operator reference to an election or approval act an asset relies on."""

EvidenceReference = Annotated[str, Field(min_length=1, max_length=512)]
"""Operator reference to documentary evidence supporting an election."""


class DirectEstimationRegime(StrEnum):
    """The two common-regime direct-estimation modalities."""

    NORMAL = "normal"
    SIMPLIFIED = "simplified"


class AmortizationMethod(StrEnum):
    """Every depreciation method or incentive an asset can elect.

    Justified amount and entity-regime free depreciation are statutory methods
    the product refuses with a cited reason; they are typed so the refusal is
    explicit rather than an unknown token.
    """

    LINEAR = "linear"
    CONSTANT_PERCENTAGE = "constant_percentage"
    SUM_OF_DIGITS = "sum_of_digits"
    APPROVED_PLAN = "approved_plan"
    INTANGIBLE_USEFUL_LIFE = "intangible_useful_life"
    INTANGIBLE_INDEFINITE_LIFE = "intangible_indefinite_life"
    GOODWILL = "goodwill"
    LOW_VALUE_FREE = "low_value_free"
    RESEARCH_DEVELOPMENT_FREE = "research_development_free"
    RESEARCH_DEVELOPMENT_BUILDING = "research_development_building"
    CHARGING_INFRASTRUCTURE_FREE = "charging_infrastructure_free"
    ELECTRIC_VEHICLE_FREE = "electric_vehicle_free"
    JUSTIFIED_AMOUNT = "justified_amount"
    SMALL_ENTERPRISE_EMPLOYMENT_FREE = "small_enterprise_employment_free"
    RENEWABLE_SELF_CONSUMPTION_FREE = "renewable_self_consumption_free"
    ENTITY_REGIME_FREE = "entity_regime_free"


FREE_AMOUNT_METHODS: frozenset[AmortizationMethod] = frozenset(
    {
        AmortizationMethod.LOW_VALUE_FREE,
        AmortizationMethod.RESEARCH_DEVELOPMENT_FREE,
        AmortizationMethod.CHARGING_INFRASTRUCTURE_FREE,
        AmortizationMethod.ELECTRIC_VEHICLE_FREE,
        AmortizationMethod.SMALL_ENTERPRISE_EMPLOYMENT_FREE,
        AmortizationMethod.RENEWABLE_SELF_CONSUMPTION_FREE,
    },
)
"""Methods whose per-period amount is the taxpayer's bounded choice."""

WORKFORCE_CONDITIONED_METHODS: frozenset[AmortizationMethod] = frozenset(
    {
        AmortizationMethod.SMALL_ENTERPRISE_EMPLOYMENT_FREE,
        AmortizationMethod.RENEWABLE_SELF_CONSUMPTION_FREE,
    },
)
"""Incentives conditioned on the taxpayer's average workforce (LIS art. 102.1, DA 17a.1)."""


class AcquiredCondition(StrEnum):
    """Whether the asset was first put into operation by this taxpayer."""

    NEW = "new"
    USED = "used"


ACQUIRED_CONDITION_FACTS: Final[Mapping[AcquiredCondition, tuple[str, ...]]] = MappingProxyType(
    {
        AcquiredCondition.NEW: (),
        AcquiredCondition.USED: ("building_construction_date", "used_original_price"),
    },
)
"""The facts an element states only under the condition it was acquired in; under no other may it state them."""


class DigitOrder(StrEnum):
    """Sum-of-digits numbering order admitted by RIS art. 6.1.a."""

    DESCENDING = "descending"
    ASCENDING = "ascending"


class OriginalPriceDetermination(StrEnum):
    """How the originating price of a used element is established (RIS art. 4.3.b-c)."""

    KNOWN = "known"
    EXPERT_VALUATION = "expert_valuation"


class PlanApprovalKind(StrEnum):
    """How the administration accepted an amortization plan (RIS art. 7.6-7.7)."""

    EXPRESS = "express"
    AMENDED_WITH_CONSENT = "amended_with_consent"
    SILENCE = "silence"


def require_euro_cents(value: Decimal, *, allow_zero: bool, label: str = "amount") -> Decimal:
    """Return a finite, non-negative (or positive) Decimal that is exact to euro cents."""
    if not value.is_finite() or value < Decimal("0") or (not allow_zero and value == Decimal("0")):
        sign = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{label} must be a finite {sign} Decimal")
    if value != round_to_cents(value):
        raise ValueError(f"{label} must be rounded to euro cents")
    return value


def require_free_depreciation_facts(
    method: AmortizationMethod,
    facts: tuple[object | None, ...],
    *,
    subject: str,
) -> None:
    """Refuse a record whose free-depreciation election facts disagree with its method.

    Only the low-value method carries the election and annual-cap provenance, and
    it carries every one of those facts; any other method carries none of them.
    """
    if method is AmortizationMethod.LOW_VALUE_FREE:
        if any(value is None for value in facts):
            raise ActividadAssetValidationError(
                context={"subject": subject},
                translated_message="ledger.actividad_asset.errors.free_depreciation_requires_provenance",
            )
    elif any(value is not None for value in facts):
        raise ActividadAssetValidationError(
            context={"subject": subject},
            translated_message="ledger.actividad_asset.errors.free_depreciation_only_low_value",
        )


class PlanAnnualAmount(BaseModel):
    """The amortization an approved plan distributes to one tax year."""

    model_config = STRICT_FROZEN_CONFIG

    tax_year: FilingYear
    amount: Amount

    @field_validator("amount")
    @classmethod
    def _require_positive_cents(cls, value: Decimal) -> Decimal:
        return require_euro_cents(value, allow_zero=False)


class ApprovedAmortizationPlan(BaseModel):
    """An administratively approved temporal distribution of amortization."""

    model_config = STRICT_FROZEN_CONFIG

    approval_reference: ElectionReference
    approval_kind: PlanApprovalKind
    submitted_on: date
    resolved_on: date
    annual_amounts: tuple[PlanAnnualAmount, ...] = Field(min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_distribution(self) -> Self:
        if self.resolved_on < self.submitted_on:
            raise ActividadAssetValidationError(
                context={"field": "resolved_on"},
                translated_message="ledger.actividad_asset.errors.plan_resolution_precedes_submission",
            )
        years = [item.tax_year for item in self.annual_amounts]
        if len(set(years)) != len(years):
            raise ActividadAssetValidationError(
                context={"field": "annual_amounts"},
                translated_message="ledger.actividad_asset.errors.plan_year_repeated",
            )
        if years != sorted(years):
            raise ActividadAssetValidationError(
                context={"field": "annual_amounts"},
                translated_message="ledger.actividad_asset.errors.plan_years_not_ascending",
            )
        return self

    def amount_for(self, tax_year: int) -> Decimal | None:
        """Return the approved amount for a tax year, or None when undistributed."""
        return next((item.amount for item in self.annual_amounts if item.tax_year == tax_year), None)

    @property
    def total(self) -> Decimal:
        """Return the sum of every distributed amount."""
        return sum((item.amount for item in self.annual_amounts), Decimal("0"))


class DefiniteUsefulLife(BaseModel):
    """Evidence of the end of an intangible asset's definite useful life."""

    model_config = STRICT_FROZEN_CONFIG

    ends_on: date
    evidence_reference: EvidenceReference


class SmallEnterpriseEvidence(BaseModel):
    """Evidence that the asset was made available in a reduced-size period."""

    model_config = STRICT_FROZEN_CONFIG

    evidence_reference: EvidenceReference
    made_available_on: date
    prior_period_net_turnover: Amount

    @field_validator("prior_period_net_turnover")
    @classmethod
    def _require_cents_turnover(cls, value: Decimal) -> Decimal:
        return require_euro_cents(value, allow_zero=True)


class UsedAssetOriginalPrice(BaseModel):
    """The originating price an element acquired used takes as the base of the maximum coefficient.

    RIS art. 4.3.b lets a taxpayer who knows the original acquisition price or
    production cost apply the maximum linear coefficient to it.  Art. 4.3.c
    lets one who does not know it determine it by expert valuation and then
    proceed as in letter b, so a valuation must name the report it rests on.
    The price is the depreciable price of the whole element, land excluded.
    The resolver applies the allocation share the asset's basis states, which
    is one where that basis is already allocated, so the price of an
    already-allocated basis is entered already allocated.
    """

    model_config = STRICT_FROZEN_CONFIG

    determination: OriginalPriceDetermination
    original_price: Amount
    evidence_reference: EvidenceReference | None = None

    @field_validator("original_price")
    @classmethod
    def _require_positive_cents(cls, value: Decimal) -> Decimal:
        return require_euro_cents(value, allow_zero=False, label="original_price")

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_valuation_evidence(self) -> Self:
        if self.determination is OriginalPriceDetermination.EXPERT_VALUATION and self.evidence_reference is None:
            raise ActividadAssetValidationError(
                context={"field": "evidence_reference"},
                translated_message="ledger.actividad_asset.errors.original_price_expert_requires_evidence",
            )
        return self


class LowValueElection(BaseModel):
    """Evidence for the EUR 300 new-material free-depreciation election."""

    model_config = STRICT_FROZEN_CONFIG

    election_reference: ElectionReference
    new_material_evidence_reference: EvidenceReference


class ChargingInfrastructureEvidence(BaseModel):
    """The two documents LIS DA 18a.3 requires for charging infrastructure."""

    model_config = STRICT_FROZEN_CONFIG

    technical_documentation_reference: EvidenceReference
    installation_certificate_reference: EvidenceReference


class RenewableInstallationPurpose(StrEnum):
    """The two installation families LIS DA 17a.1 admits."""

    ELECTRICITY_SELF_CONSUMPTION = "electricity_self_consumption"
    THERMAL_OWN_USE = "thermal_own_use"


class RenewableDocumentationKind(StrEnum):
    """The documents LIS DA 17a.6 accepts as proof of renewable energy use."""

    OPERATING_AUTHORISATION = "operating_authorisation"
    """Letter a): the Autorizacion de Explotacion of a generating installation."""

    SURPLUS_REGISTRATION = "surplus_registration"
    """Letter a): the RAIPREE inscription of an installation with surpluses."""

    LOW_VOLTAGE_CERTIFICATE = "low_voltage_certificate"
    """Letter a): the Certificado de Instalaciones Electricas below 100 kW."""

    RENEWABLE_GAS_REGISTRATION = "renewable_gas_registration"
    """Letter b): the inscription of a renewable-gas production installation."""

    THERMAL_PROCESS_REGISTRATION = "thermal_process_registration"
    """Letter c): the regional inscription or report of industrial or process heat and cold."""

    ENERGY_EFFICIENCY_CERTIFICATE = "energy_efficiency_certificate"
    """Letter d): the after-works energy-efficiency certificate of climate or hot-water systems."""


_HOURS_PER_DAY = 24
_SUM_OF_DIGITS_PERIOD_YEARS_LIMIT = 100

_ELECTRICITY_DOCUMENTS = frozenset(
    {
        RenewableDocumentationKind.OPERATING_AUTHORISATION,
        RenewableDocumentationKind.SURPLUS_REGISTRATION,
        RenewableDocumentationKind.LOW_VOLTAGE_CERTIFICATE,
    },
)


class RenewableSelfConsumptionEvidence(BaseModel):
    """The installation facts and document LIS DA 17a requires.

    Electricity documents prove an electricity installation and the other
    letters a thermal one.  A thermal installation must replace one using
    fossil energy (DA 17a.1).  An installation the Codigo Tecnico de la
    Edificacion makes mandatory qualifies only for the cost share above the
    mandatory power (DA 17a.5); declaring it is how that share is refused
    rather than silently charged at full cost.
    """

    model_config = STRICT_FROZEN_CONFIG

    purpose: RenewableInstallationPurpose
    documentation_kind: RenewableDocumentationKind
    documentation_reference: EvidenceReference
    made_available_on: date
    replaces_fossil_installation: bool
    required_by_building_code: bool

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_documentation(self) -> Self:
        electricity = self.purpose is RenewableInstallationPurpose.ELECTRICITY_SELF_CONSUMPTION
        if electricity != (self.documentation_kind in _ELECTRICITY_DOCUMENTS):
            raise ActividadAssetValidationError(
                context={"field": "documentation_kind", "purpose": self.purpose.value},
                translated_message="ledger.actividad_asset.errors.renewable_documentation_mismatch",
            )
        return self


ELECTION_FACT_ADMISSION: Final[Mapping[str, frozenset[AmortizationMethod]]] = MappingProxyType(
    {
        "linear_coefficient": frozenset({AmortizationMethod.LINEAR, AmortizationMethod.CONSTANT_PERCENTAGE}),
        "shift_hours_per_day": frozenset({AmortizationMethod.LINEAR}),
        "used_original_price": frozenset({AmortizationMethod.LINEAR}),
        "small_enterprise": frozenset(
            {
                AmortizationMethod.LINEAR,
                AmortizationMethod.INTANGIBLE_INDEFINITE_LIFE,
                AmortizationMethod.GOODWILL,
                AmortizationMethod.SMALL_ENTERPRISE_EMPLOYMENT_FREE,
            },
        ),
        "sum_of_digits_period_years": frozenset({AmortizationMethod.SUM_OF_DIGITS}),
        "digit_order": frozenset({AmortizationMethod.SUM_OF_DIGITS}),
        "approved_plan": frozenset({AmortizationMethod.APPROVED_PLAN}),
        "useful_life": frozenset({AmortizationMethod.INTANGIBLE_USEFUL_LIFE}),
        "low_value": frozenset({AmortizationMethod.LOW_VALUE_FREE}),
        "research_development_evidence_reference": frozenset(
            {AmortizationMethod.RESEARCH_DEVELOPMENT_FREE, AmortizationMethod.RESEARCH_DEVELOPMENT_BUILDING},
        ),
        "charging_infrastructure": frozenset({AmortizationMethod.CHARGING_INFRASTRUCTURE_FREE}),
        "renewable_self_consumption": frozenset({AmortizationMethod.RENEWABLE_SELF_CONSUMPTION_FREE}),
    }
)
"""The methods that consume each optional fact of an election; no other method may carry it."""

ELECTION_REQUIRED_FACTS: Final[Mapping[AmortizationMethod, tuple[str, ...]]] = MappingProxyType(
    {
        AmortizationMethod.LINEAR: ("authority_class_key",),
        AmortizationMethod.CONSTANT_PERCENTAGE: ("authority_class_key",),
        AmortizationMethod.SUM_OF_DIGITS: ("authority_class_key", "sum_of_digits_period_years", "digit_order"),
        AmortizationMethod.APPROVED_PLAN: ("approved_plan",),
        AmortizationMethod.INTANGIBLE_USEFUL_LIFE: ("useful_life",),
        AmortizationMethod.LOW_VALUE_FREE: ("low_value",),
        AmortizationMethod.RESEARCH_DEVELOPMENT_FREE: ("research_development_evidence_reference",),
        AmortizationMethod.RESEARCH_DEVELOPMENT_BUILDING: (
            "authority_class_key",
            "research_development_evidence_reference",
        ),
        AmortizationMethod.CHARGING_INFRASTRUCTURE_FREE: ("charging_infrastructure",),
        AmortizationMethod.ELECTRIC_VEHICLE_FREE: ("authority_class_key",),
        AmortizationMethod.SMALL_ENTERPRISE_EMPLOYMENT_FREE: ("authority_class_key", "small_enterprise"),
        AmortizationMethod.RENEWABLE_SELF_CONSUMPTION_FREE: ("authority_class_key", "renewable_self_consumption"),
    }
)
"""The facts an election of each method must state; a method not listed needs none."""

ELECTION_CHOSEN_FACTS: Final[Mapping[AmortizationMethod, tuple[str, ...]]] = MappingProxyType(
    {
        AmortizationMethod.LINEAR: ("linear_coefficient",),
        AmortizationMethod.CONSTANT_PERCENTAGE: ("linear_coefficient",),
    }
)
"""The facts of each method that are the taxpayer's own choice, which a new election states.

RIS art. 4.1 makes the official table a corridor between its maximum coefficient and
the one its maximum period implies, and RIS art. 5 applies the constant percentage to
a coefficient taken from that table, so the coefficient is chosen rather than implied.
A recorded election that states none still resolves at the table maximum, so a history
recorded before this rule keeps its charges; only a new or changed election must say it.
"""


class ActivityAssetAmortizationElection(CachedIdentityModel):
    """Regime, table class, method and the facts the chosen method requires.

    The structural validator admits each optional fact only for the methods
    that consume it, so an election cannot carry an unused rate lever.
    """

    model_config = STRICT_FROZEN_CONFIG

    regime: DirectEstimationRegime
    method: AmortizationMethod
    authority_class_key: ClassKey | None = Field(default=None, min_length=1, max_length=64)
    linear_coefficient: Share | None = None
    shift_hours_per_day: Decimal | None = None
    sum_of_digits_period_years: int | None = Field(default=None, ge=1, le=_SUM_OF_DIGITS_PERIOD_YEARS_LIMIT)
    digit_order: DigitOrder | None = None
    approved_plan: ApprovedAmortizationPlan | None = None
    useful_life: DefiniteUsefulLife | None = None
    small_enterprise: SmallEnterpriseEvidence | None = None
    low_value: LowValueElection | None = None
    research_development_evidence_reference: EvidenceReference | None = None
    charging_infrastructure: ChargingInfrastructureEvidence | None = None
    renewable_self_consumption: RenewableSelfConsumptionEvidence | None = None
    used_original_price: UsedAssetOriginalPrice | None = None

    def stated_references(self) -> tuple[str, ...]:
        """Every evidence, approval and election reference this election states."""
        charging = self.charging_infrastructure
        renewable = self.renewable_self_consumption
        used = self.used_original_price
        return tuple(
            reference
            for reference in (
                *self._method_evidence_references(),
                self.research_development_evidence_reference,
                charging.technical_documentation_reference if charging is not None else None,
                charging.installation_certificate_reference if charging is not None else None,
                renewable.documentation_reference if renewable is not None else None,
                used.evidence_reference if used is not None else None,
            )
            if reference is not None
        )

    def _method_evidence_references(self) -> tuple[str | None, ...]:
        """Collect the evidence and elections for plan, useful life and enterprise methods."""
        plan = self.approved_plan
        useful_life = self.useful_life
        small = self.small_enterprise
        low_value = self.low_value
        return (
            plan.approval_reference if plan is not None else None,
            useful_life.evidence_reference if useful_life is not None else None,
            small.evidence_reference if small is not None else None,
            low_value.election_reference if low_value is not None else None,
            low_value.new_material_evidence_reference if low_value is not None else None,
        )

    @field_validator("linear_coefficient")
    @classmethod
    def _require_fraction(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or not Decimal("0") < value <= Decimal("1")):
            raise ValueError("linear_coefficient must be a finite Decimal fraction in (0, 1]")
        return value

    @field_validator("shift_hours_per_day")
    @classmethod
    def _require_multi_shift_hours(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (not value.is_finite() or not Decimal("0") < value <= _HOURS_PER_DAY):
            raise ValueError("shift_hours_per_day must be a finite Decimal in (0, 24]")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_method_shape(self) -> Self:
        for field_name, methods in ELECTION_FACT_ADMISSION.items():
            self._admit(field_name, getattr(self, field_name), methods)
        for field_name in ELECTION_REQUIRED_FACTS.get(self.method, ()):
            if getattr(self, field_name) is None:
                raise ActividadAssetValidationError(
                    context={"method": self.method.value, "field": field_name},
                    translated_message="ledger.actividad_asset.errors.election_requires_fact",
                )
        if self.shift_hours_per_day is not None and self.small_enterprise is not None:
            raise ActividadAssetValidationError(
                context={"field": "shift_hours_per_day"},
                translated_message="ledger.actividad_asset.errors.election_multi_shift_with_small_enterprise",
            )
        return self

    def require_chosen_facts(self) -> None:
        """Refuse a new or changed election that leaves out a fact the taxpayer must choose.

        Raises:
            ActividadAssetError: One refusal that names every chosen fact the election omits.
        """
        raise_combined(
            [
                ActividadAssetValidationError(
                    context={"method": self.method.value, "field": field_name},
                    translated_message="ledger.actividad_asset.errors.election_requires_fact",
                )
                for field_name in ELECTION_CHOSEN_FACTS.get(self.method, ())
                if getattr(self, field_name) is None
            ]
        )

    def _admit(self, field_name: str, value: object, methods: frozenset[AmortizationMethod]) -> None:
        if value is not None and self.method not in methods:
            raise ActividadAssetValidationError(
                context={"method": self.method.value, "field": field_name},
                translated_message="ledger.actividad_asset.errors.election_fact_not_of_method",
            )

    @cached_property
    def fingerprint(self) -> str:
        """Return the stable identity used to judge a change of method."""
        absent_facts: set[str] = {"used_original_price"} if self.used_original_price is None else set()
        return content_hash_hex(self.model_dump(mode="json", exclude=absent_facts))


__all__ = [
    "ACQUIRED_CONDITION_FACTS",
    "ELECTION_CHOSEN_FACTS",
    "ELECTION_FACT_ADMISSION",
    "ELECTION_REQUIRED_FACTS",
    "FREE_AMOUNT_METHODS",
    "WORKFORCE_CONDITIONED_METHODS",
    "AcquiredCondition",
    "ActivityAssetAmortizationElection",
    "AmortizationMethod",
    "ApprovedAmortizationPlan",
    "ChargingInfrastructureEvidence",
    "DefiniteUsefulLife",
    "DigitOrder",
    "DirectEstimationRegime",
    "ElectionReference",
    "EvidenceReference",
    "LowValueElection",
    "OriginalPriceDetermination",
    "PlanAnnualAmount",
    "PlanApprovalKind",
    "RenewableDocumentationKind",
    "RenewableInstallationPurpose",
    "RenewableSelfConsumptionEvidence",
    "SmallEnterpriseEvidence",
    "UsedAssetOriginalPrice",
]
