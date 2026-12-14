"""Renta deductible-expense observations derived from ledger facts.

:class:`RentaDeductibleExpenseFact` is evaluated through
:func:`evaluate_renta_deductibility` using :class:`CategoryProfile` and
:class:`RentaDeductibilityContext`; eligible
:class:`RentaDeductibilityResult` values become
:class:`RentaDeductibleExpenseObservation` records routed through the dated
facts-registry mapping to :data:`CasillaId` bindings for
:class:`~cadrumo.core.modelo.Modelo` (``Modelo('100')``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.aggregation import BindingSourceKind
from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_year import FilingYear
from ...core.identity.transaction_ids import TransactionId
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.unit_proportion import UnitProportion, is_unit_proportion
from ..calculations.registry.authority_artifact import AuthorityComponentCodecError
from ..calculations.registry.form_codes import form_for_role
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.renta_expense_policy import renta_expense_policy_declarations
from ..categories.profile import CategoryProfile
from ..categories.proportionality import (
    CategoryCitation,
    ProportionalityKind,
    ProportionalityRule,
    StatutoryCapVariant,
)
from ..categories.spending_category import SpendingCategory, SpendingCategoryFamily, family_for
from ..categories.spending_category_catalogue import require_spending_category, resolve_spending_category_catalogue
from ..contribuyente.ccaa import CCAA
from .errors import RentaRegularizationUnroutedError, RentaValidationError
from .first_slice_routing import (
    RegularizationFlow,
    resolve_first_slice_expense_routing,
    resolve_first_slice_regularization_routing,
)

EUR_CURRENCY: Literal["EUR"] = "EUR"


class RentaExpenseDirection(StrEnum):
    """Closed direction values for first-slice Renta expense facts."""

    OUTGOING_EXPENSE = "outgoing_expense"
    REFUND = "refund"
    REVERSAL = "reversal"
    REGULARIZATION_REFUND = "regularization_refund"
    """A refund of an earlier year's charge that a later regularisation found excessive.

    It carries no invoice: the regularising body's resolution states it, and it
    lowers the expense of the year it is refunded in.
    """
    REGULARIZATION_REFUND_EXCESS = "regularization_refund_excess"
    """The part of the year's regularisation refunds above its charges of the category.

    The charges are lowered only down to nothing; the rest is a further yield of
    the activity in the year it is refunded, in the box the edition names for it.
    """


class RentaDeductibilityStatus(StrEnum):
    """Whether a ledger fact can produce a Renta calculation observation."""

    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"


class RentaDeductibilityRefusal(StrEnum):
    """Why a category rule refused a row, for refusals that ask the operator for something.

    Attributes:
        EXCLUSIVE_USE_REQUIRED: The category deducts only an element used
            exclusively for the activity, and the row states shared use.
        MISSING_OWNERSHIP_SHARE: The category deducts the owned part of the
            dwelling, and no source states the ownership share.
    """

    EXCLUSIVE_USE_REQUIRED = "exclusive_use_required"
    MISSING_OWNERSHIP_SHARE = "missing_ownership_share"


class RentaInvoiceEvidenceStatus(StrEnum):
    """Invoice-evidence state carried by the Renta observation."""

    NONE = "none"
    LINKED = "linked"


class RentaReconciliationStatus(StrEnum):
    """Transaction/invoice reconciliation state for duplicate prevention."""

    TRANSACTION_ONLY = "transaction_only"
    LINKED_INVOICE = "linked_invoice"


class _RentaStrictFrozenModel(BaseModel):
    """Shared strict immutable boundary model."""

    model_config = STRICT_FROZEN_CONFIG


class RentaDeductibilityContext(_RentaStrictFrozenModel):
    """Inputs that affect proportionality but are not ledger facts."""

    profile_year: FilingYear
    usage_ratios: dict[SpendingCategory, Decimal] = Field(default_factory=dict)
    statutory_cap_days: Decimal | None = Field(default=None, gt=Decimal("0"))
    statutory_cap_variant_id: str | None = Field(default=None, min_length=1, max_length=64)
    statutory_cap_person_count: int = Field(default=1, ge=1)
    statutory_cap_variant_person_counts: Mapping[str, int] = Field(default_factory=dict)
    """How many insured persons fall under each annual cap variant, keyed by variant id.

    LIRPF art. 30.2.5.a caps the seguro de enfermedad premium at 500 euros per person
    or 1.500 for a person with discapacidad, so the lawful cap is a SUM over two
    populations rather than one amount times one count. A single
    :attr:`statutory_cap_person_count` cannot express that, and using it alone applies
    the lower limb to everybody -- which understates the allowance for exactly the
    people the higher limb exists for.
    """
    ownership_share: UnitProportion | None = None
    """The taxpayer's ownership share of the partly affected dwelling.

    A usage-ratio rule that declares ``requires_ownership_share`` deducts the
    area ratio of the owned part only. ``None`` means no source states the
    share, and such a rule refuses rather than assume sole ownership.
    """
    register_owned_transaction_ids: frozenset[str] = frozenset()
    """Ledger rows the activity-asset register declares as an asset's acquisition.

    The register deducts such a purchase through its amortization schedule and
    withholds the row from the expense total, so the row never counts against a
    statutory cap that several rows share.
    """
    iva_deduction_ratio: UnitProportion | None = None
    """Fraction of the fact's input IVA the activity affords a right to deduct (LIVA arts. 94/104).

    ``None`` (the default) means the axis has not been evaluated for this fact and
    preserves the historic base-only behaviour: when an invoice-evidenced
    ``taxable_base`` is known, only that net-of-IVA base becomes the IRPF-deductible
    cost. That is correct for the common case (an activity with full deduction
    rights recovers its input IVA through Modelo 303, so the IVA is not also an
    IRPF expense), but it is silently wrong whenever the activity's right to deduct
    is less than total: PGC NRV 12.ª treats non-recoverable input IVA as part of
    the acquisition cost, so the portion the taxpayer cannot deduct for IVA
    purposes must join the IRPF gasto. Populating this field with the resolved
    IVA-deduction percentage (``1`` for full deduction, ``0`` for a wholly exempt
    activity with no right to deduct, a fractional value under prorrata general or
    especial) makes ``1 - iva_deduction_ratio`` of ``iva_amount`` join the
    deductible base. See :func:`evaluate_renta_deductibility`.

    Populated by :func:`~application.aggregation.renta_ledger.resolve_category_deduction_rules`:
    a wholly ``EXENTO`` ``iva.regime`` profile fact resolves to ``0`` outright;
    otherwise the bucket's ``domain.prorrata_register.ProrrataRegister``
    whole-entity entry for the ejercicio contributes, under ``GENERAL`` or
    ``ESPECIAL``, its definitive percentage for the M100 annual return
    (``resolve_annual_iva_deduction``) and its in-force provisional percentage for
    the M130 quarterly path (``resolve_iva_deduction_ratio``).
    """
    residence_ccaa: CCAA | None = None
    """Optional residence axis consumed by the governed territorial policy."""

    @field_validator("usage_ratios", mode="after")
    @classmethod
    @pydantic_validation_boundary
    def _usage_ratios_in_bounds(cls, value: dict[SpendingCategory, Decimal]) -> dict[SpendingCategory, Decimal]:
        for category, ratio in value.items():
            _require_decimal(ratio, f"usage ratio for {category.value!r}")
            if not is_unit_proportion(ratio):
                raise RentaValidationError(f"usage ratio for {category.value!r} must be in [0, 1]")
        return {category: value[category] for category in sorted(value, key=lambda item: item.value)}

    @field_validator("statutory_cap_days")
    @classmethod
    @pydantic_validation_boundary
    def _cap_days_decimal(cls, value: Decimal | None) -> Decimal | None:
        if value is not None:
            _require_decimal(value, "statutory_cap_days")
        return value


class RentaDeductibleExpenseFact(_RentaStrictFrozenModel):
    """Canonical ledger fact eligible for Renta deductibility evaluation."""

    transaction_id: TransactionId
    invoice_id: str | None = Field(default=None, min_length=1, max_length=128)
    catalogue_id: str = Field(min_length=1, max_length=128)
    operation_date: date
    invoice_issue_date: date | None = None
    posting_date: date | None = None
    payment_date: date | None = None
    # Strictly positive, where the INCOME observations that mirror this shape
    # allow zero. Not a divergence: a zero-value income observation is a
    # modelled case -- an unrouted one still has to surface, and a test asserts
    # exactly that -- while a zero-amount deductible expense is not an expense.
    # The import parse boundary agrees with this side and says why: a
    # zero-amount row "carries no flow".
    gross_amount: Decimal = Field(gt=Decimal("0"))
    taxable_base: Decimal | None = None
    iva_amount: Decimal | None = None
    recargo_amount: Decimal | None = None
    """The recargo de equivalencia the supplier surcharged, which no regime lets the payer deduct."""
    currency: Literal["EUR"] = EUR_CURRENCY
    direction: RentaExpenseDirection = RentaExpenseDirection.OUTGOING_EXPENSE
    category: SpendingCategory
    activity_key: str = Field(default="default", min_length=1, max_length=128)
    exclusive_business_use: bool = False
    """Whether the row states the element is used only for the activity.

    Produced from the row's own classification: a whole-business row states
    exclusive use, a MIXED row states shared use. A category whose rule
    requires exclusive use deducts nothing for shared use.
    """
    regularized_year: FilingYear | None = None
    """The earlier ejercicio whose charge this payment or refund regularises, or ``None`` for an ordinary charge.

    It is provenance: the regularisation is an expense of the year it is paid or
    refunded in, so it never moves the fact to the ejercicio it names.
    """

    @field_validator("gross_amount", "taxable_base", "iva_amount", "recargo_amount")
    @classmethod
    @pydantic_validation_boundary
    def _amounts_are_finite_decimals(cls, value: Decimal | None) -> Decimal | None:
        if value is not None:
            _require_decimal(value, "monetary amount")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_invoice_and_direction(self) -> RentaDeductibleExpenseFact:
        if self.invoice_id is None and self.invoice_issue_date is not None:
            raise RentaValidationError("invoice_issue_date requires invoice_id")
        if self.invoice_id is not None and self.invoice_issue_date is None:
            raise RentaValidationError("linked invoice facts require invoice_issue_date")
        if self.direction in {RentaExpenseDirection.REFUND, RentaExpenseDirection.REVERSAL} and self.invoice_id is None:
            raise RentaValidationError("refund and reversal facts must be linked to an invoice")
        if self.direction in _REGULARIZATION_REFUND_DIRECTIONS and self.regularized_year is None:
            raise RentaValidationError("a regularisation refund must name the ejercicio it regularises")
        return self

    @property
    def regularization_flow(self) -> RegularizationFlow | None:
        """Return whether this fact pays or refunds a regularisation, or ``None`` for an ordinary charge."""
        if self.regularized_year is None:
            return None
        return _regularization_flow(self.direction)

    @property
    def filing_date(self) -> date:
        """Return the filing date used for first-slice selection.

        Prefers ``invoice_issue_date`` when present, falling back to
        ``operation_date`` so observations without invoices still get a
        deterministic anchor.
        """
        return self.invoice_issue_date if self.invoice_issue_date is not None else self.operation_date

    @property
    def sign(self) -> Literal[-1, 1]:
        """Return +1 for expenses and -1 for linked corrections."""
        if self.direction is RentaExpenseDirection.OUTGOING_EXPENSE:
            return 1
        return -1


class RentaDeductibilityResult(_RentaStrictFrozenModel):
    """Deductibility evaluation result before registry binding resolution."""

    transaction_id: TransactionId
    invoice_id: str | None = Field(default=None, min_length=1, max_length=128)
    category: SpendingCategory
    category_family: SpendingCategoryFamily
    profile_year: FilingYear
    proportionality_kind: ProportionalityKind
    status: RentaDeductibilityStatus
    reason: str = Field(min_length=1, max_length=256)
    refusal: RentaDeductibilityRefusal | None = None
    gross_amount: Decimal
    deductible_amount: Decimal
    non_deductible_amount: Decimal
    applied_ratio: UnitProportion | None = None
    statutory_cap_applied: Decimal | None = Field(default=None, ge=Decimal("0"))
    legal_references: tuple[CategoryCitation, ...] = Field(min_length=1)

    @field_validator("gross_amount", "deductible_amount", "non_deductible_amount", "statutory_cap_applied")
    @classmethod
    @pydantic_validation_boundary
    def _result_amounts_are_decimals(cls, value: Decimal | None) -> Decimal | None:
        if value is not None:
            _require_decimal(value, "deductibility result amount")
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate category token and family membership against ``authority``."""
        selected = require_explicit_authority(authority, subject="Renta deductibility result")
        require_spending_category(str(self.category), authority=selected)
        if self.category_family is not family_for(self.category, authority=selected):
            raise RentaValidationError("category_family must match category")
        return self


def validate_renta_deductibility_result(
    result: RentaDeductibilityResult,
    *,
    authority: GovernedFactSource,
) -> RentaDeductibilityResult:
    """Validate an existing :class:`RentaDeductibilityResult` against ``authority``."""
    return validate_governed_model(result, authority=authority)


def create_renta_deductibility_result(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> RentaDeductibilityResult:
    """Construct and govern-validate a :class:`RentaDeductibilityResult`."""
    return load_governed_model(RentaDeductibilityResult, fields, authority=authority)


def load_renta_deductibility_result(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> RentaDeductibilityResult:
    """Decode and govern-validate a :class:`RentaDeductibilityResult` from raw data."""
    return load_governed_model(RentaDeductibilityResult, data, authority=authority, strict=strict)


def load_renta_deductibility_result_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> RentaDeductibilityResult:
    """Decode and govern-validate a :class:`RentaDeductibilityResult` from JSON."""
    return load_governed_model_json(RentaDeductibilityResult, payload, authority=authority, strict=strict)


@dataclass(frozen=True, slots=True)
class _RentaDeductibilityDecision:
    """Unsigned amounts and status produced by one proportionality rule."""

    status: RentaDeductibilityStatus
    reason: str
    deductible_amount: Decimal
    applied_ratio: Decimal | None
    statutory_cap_applied: Decimal | None
    refusal: RentaDeductibilityRefusal | None = None


def _refused(reason: str, refusal: RentaDeductibilityRefusal | None = None) -> _RentaDeductibilityDecision:
    """Return an ineligible decision that deducts nothing."""
    return _RentaDeductibilityDecision(
        status=RentaDeductibilityStatus.INELIGIBLE,
        reason=reason,
        deductible_amount=Decimal("0"),
        applied_ratio=None,
        statutory_cap_applied=None,
        refusal=refusal,
    )


def _validated_first_slice_casilla(value: object) -> CasillaId:
    """Validate a target token received from the first-slice facts mapping."""
    return validated_casilla_id(value, surface="first-slice expense routing target")


def _routable_category_tokens(
    selected_authority: GovernedFactSource,
    coordinate: date,
) -> tuple[SpendingCategory, ...]:
    """Return the categories the first slice routes, which excludes the amortizable ones."""
    catalogue = resolve_spending_category_catalogue(effective_date=coordinate, authority=selected_authority)
    amortizable = frozenset(catalogue.amortizable)
    return tuple(category for category in catalogue.categories if category not in amortizable)


def renta_first_slice_expense_routing(
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> Mapping[SpendingCategory, CasillaId]:
    """Resolve the selected dated first-slice route for production consumers.

    Returns:
        The governed mapping from spending category to its Modelo 100 first-slice
        destination, for the revision selected at ``effective_date``.
    """
    selected = require_governed_fact_authority(authority, subject="first-slice routing")
    try:
        routing = resolve_first_slice_expense_routing(
            category_type=SpendingCategory,
            category_tokens=_routable_category_tokens,
            casilla_factory=_validated_first_slice_casilla,
            model_code=Modelo("100").value,
            fact_id="modelo-100-first-slice-expense-routing-mapping",
            effective_date=effective_date,
            authority=selected,
        )
    except (AuthorityComponentCodecError, TypeError, ValueError) as exc:
        raise RentaValidationError(
            "first-slice expense routing declaration is absent or malformed",
        ) from exc
    return routing


def renta_first_slice_regularization_routing(
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> Mapping[tuple[SpendingCategory, RegularizationFlow], CasillaId]:
    """Resolve where the edition selected at ``effective_date`` places a regularisation paid or refunded.

    Returns:
        The governed mapping from (category, flow) to the Modelo 100 box; empty
        when the edition declares no regularisation route.
    """
    selected = require_governed_fact_authority(authority, subject="first-slice routing")
    try:
        return resolve_first_slice_regularization_routing(
            category_type=SpendingCategory,
            category_tokens=_routable_category_tokens,
            casilla_factory=_validated_first_slice_casilla,
            model_code=Modelo("100").value,
            fact_id="modelo-100-first-slice-expense-routing-mapping",
            effective_date=effective_date,
            authority=selected,
        )
    except (AuthorityComponentCodecError, TypeError, ValueError) as exc:
        raise RentaValidationError(
            "first-slice expense routing declaration is absent or malformed",
        ) from exc


def renta_observation_defaults(authority: GovernedFactSource) -> Mapping[str, object]:
    """Supply governed default fields for :class:`RentaDeductibleExpenseObservation`."""
    return {"modelo": form_for_role("renta.annual", authority=authority)}


class RentaDeductibleExpenseObservation(_RentaStrictFrozenModel):
    """Binding-ready Renta expense observation for the first Modelo 100 slice."""

    observation_id: str = Field(min_length=1, max_length=256)
    source_kind: Literal[BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION] = (
        BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION
    )
    modelo: str = Field(min_length=1, max_length=16)
    period: Literal["0A"] = "0A"
    tax_year: FilingYear
    activity_key: str = Field(min_length=1, max_length=128)
    target_casilla_id: CasillaId
    transaction_id: TransactionId
    invoice_id: str | None = Field(default=None, min_length=1, max_length=128)
    catalogue_id: str = Field(min_length=1, max_length=128)
    operation_date: date
    invoice_issue_date: date | None = None
    posting_date: date | None = None
    payment_date: date | None = None
    filing_date: date
    gross_amount: Decimal
    taxable_base: Decimal | None = None
    iva_amount: Decimal | None = None
    deductible_amount: Decimal
    non_deductible_amount: Decimal
    currency: Literal["EUR"] = EUR_CURRENCY
    direction: RentaExpenseDirection
    sign: Literal[-1, 1]
    category: SpendingCategory
    category_family: SpendingCategoryFamily
    profile_year: FilingYear
    proportionality_kind: ProportionalityKind
    applied_ratio: UnitProportion | None = None
    invoice_evidence_status: RentaInvoiceEvidenceStatus
    reconciliation_status: RentaReconciliationStatus
    legal_references: tuple[CategoryCitation, ...] = Field(min_length=1)
    regularized_year: FilingYear | None = None
    """The earlier ejercicio a regularisation payment or refund settles, carried as provenance."""

    @field_validator("gross_amount", "taxable_base", "iva_amount", "deductible_amount", "non_deductible_amount")
    @classmethod
    @pydantic_validation_boundary
    def _observation_amounts_are_decimals(cls, value: Decimal | None) -> Decimal | None:
        if value is not None:
            _require_decimal(value, "observation amount")
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_period_and_invoice_state(self) -> RentaDeductibleExpenseObservation:
        if not Period.from_year_and_code(self.tax_year, "0A").contains(self.filing_date):
            raise RentaValidationError("filing_date must fall inside the observation tax year")
        _validate_expense_invoice_state(self)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate model role, category family, and target box routing against ``authority``."""
        selected = require_explicit_authority(authority, subject="Renta expense observation")
        expected_modelo = form_for_role("renta.annual", authority=selected)
        if self.modelo != expected_modelo:
            raise RentaValidationError(f"modelo must equal {expected_modelo!r}; got {self.modelo!r}")
        require_spending_category(str(self.category), authority=selected)
        if self.category_family is not family_for(self.category, authority=selected):
            raise RentaValidationError("category_family must match category")
        if self.regularized_year is None:
            target_casilla_id = renta_first_slice_expense_routing(
                effective_date=self.filing_date,
                authority=selected,
            ).get(self.category)
        else:
            flow = _regularization_flow(self.direction)
            target_casilla_id = renta_first_slice_regularization_routing(
                effective_date=self.filing_date,
                authority=selected,
            ).get((self.category, flow))
        if target_casilla_id is None or self.target_casilla_id != target_casilla_id:
            raise RentaValidationError("target_casilla_id must match the first-slice category mapping")
        return self


def validate_renta_deductible_expense_observation(
    observation: RentaDeductibleExpenseObservation,
    *,
    authority: GovernedFactSource,
) -> RentaDeductibleExpenseObservation:
    """Validate an existing :class:`RentaDeductibleExpenseObservation` against ``authority``."""
    return validate_governed_model(observation, authority=authority)


def create_renta_deductible_expense_observation(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> RentaDeductibleExpenseObservation:
    """Construct and govern-validate a :class:`RentaDeductibleExpenseObservation`."""
    return load_governed_model(
        RentaDeductibleExpenseObservation,
        fields,
        authority=authority,
        defaults=renta_observation_defaults,
    )


def load_renta_deductible_expense_observation(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> RentaDeductibleExpenseObservation:
    """Decode and govern-validate a :class:`RentaDeductibleExpenseObservation` from raw data."""
    return load_governed_model(
        RentaDeductibleExpenseObservation,
        data,
        authority=authority,
        defaults=renta_observation_defaults,
        strict=strict,
    )


def load_renta_deductible_expense_observation_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> RentaDeductibleExpenseObservation:
    """Decode and govern-validate a :class:`RentaDeductibleExpenseObservation` from JSON."""
    return load_governed_model_json(
        RentaDeductibleExpenseObservation,
        payload,
        authority=authority,
        defaults=renta_observation_defaults,
        strict=strict,
    )


def _regularization_flow(direction: RentaExpenseDirection) -> RegularizationFlow:
    if direction is RentaExpenseDirection.OUTGOING_EXPENSE:
        return RegularizationFlow.PAYMENT
    if direction is RentaExpenseDirection.REGULARIZATION_REFUND_EXCESS:
        return RegularizationFlow.REFUND_EXCESS
    return RegularizationFlow.REFUND


def split_regularization_refund(
    observation: RentaDeductibleExpenseObservation,
    *,
    excess: Decimal,
    authority: GovernedFactSource | None = None,
) -> tuple[RentaDeductibleExpenseObservation, ...]:
    """Split a regularisation refund into the part that lowers the year's charges and its ``excess``.

    The excess is the part of the refund the year's charges of its category
    cannot absorb; the edition places it as a further yield of the activity
    (Manual Renta, "regularización de las cuotas del RETA"). The parts keep the
    refund's figures between them: the lowering part keeps what the excess does
    not take, and is dropped when the excess takes the whole refund.

    Raises:
        RentaValidationError: ``observation`` is no regularisation refund, or
            ``excess`` is not between nothing and the whole refund.
        RentaRegularizationUnroutedError: The edition gives the excess no box.
    """
    if observation.direction is not RentaExpenseDirection.REGULARIZATION_REFUND:
        raise RentaValidationError("only a regularisation refund has an excess over the year's charges")
    refunded = -observation.deductible_amount
    if not Decimal(0) < excess <= refunded:
        raise RentaValidationError(f"a refund of {refunded} cannot leave an excess of {excess}")
    selected = require_governed_fact_authority(authority, subject="Renta expense observation")
    target_casilla_id = renta_first_slice_regularization_routing(
        effective_date=observation.filing_date,
        authority=selected,
    ).get((observation.category, RegularizationFlow.REFUND_EXCESS))
    if target_casilla_id is None:
        raise RentaRegularizationUnroutedError(
            f"the {observation.tax_year} edition gives no box to a regularisation refund above the year's "
            f"{observation.category.value!r} charges"
        )
    payload = observation.model_dump()
    excess_part = load_renta_deductible_expense_observation(
        payload
        | {
            "observation_id": f"{observation.observation_id}:regularization-excess",
            "target_casilla_id": target_casilla_id,
            "direction": RentaExpenseDirection.REGULARIZATION_REFUND_EXCESS,
            "gross_amount": -excess,
            "taxable_base": None,
            "iva_amount": None,
            "deductible_amount": -excess,
            "non_deductible_amount": Decimal("0.00"),
        },
        authority=selected,
    )
    if excess == refunded:
        return (excess_part,)
    lowering_part = load_renta_deductible_expense_observation(
        payload
        | {
            "gross_amount": observation.gross_amount + excess,
            "deductible_amount": observation.deductible_amount + excess,
        },
        authority=selected,
    )
    return (lowering_part, excess_part)


def _validate_expense_invoice_state(observation: RentaDeductibleExpenseObservation) -> None:
    if observation.invoice_id is None and observation.invoice_issue_date is not None:
        raise RentaValidationError("invoice_issue_date requires invoice_id")
    if observation.invoice_id is None and observation.invoice_evidence_status is not RentaInvoiceEvidenceStatus.NONE:
        raise RentaValidationError("transaction-only observations must not declare linked invoice evidence")
    if (
        observation.invoice_id is not None
        and observation.invoice_evidence_status is not RentaInvoiceEvidenceStatus.LINKED
    ):
        raise RentaValidationError("linked invoice observations must declare linked invoice evidence")


def normalize_spending_category(
    value: SpendingCategory | str,
    *,
    authority: GovernedFactSource | None = None,
) -> SpendingCategory:
    """Normalize persisted category identifiers to closed enum members.

    Returns:
        The :class:`SpendingCategory` member for the given value.
    """
    if isinstance(value, SpendingCategory):
        if authority is not None:
            return require_spending_category(str(value), authority=authority)
        return value
    selected = require_governed_fact_authority(authority, subject="spending category catalogue")
    return require_spending_category(value, authority=selected)


def resolve_region_category_profiles(
    profile_year: int,
    *,
    authority: GovernedFactSource | None = None,
) -> Mapping[CCAA, Mapping[SpendingCategory, CategoryProfile]]:
    """Return the territorial-regime category-profile overrides for a filing year.

    The override layer is provisioned but deliberately empty: the only genuinely
    region-varying expense-side regimes reach the base through their own dedicated
    bindings (the Reserva para Inversiones en Canarias, Ley 19/1994 art. 27, is
    modelled as its own binding, not a :class:`SpendingCategory` profile), and the
    Ceuta/Melilla benefit is an art. 68.4 cuota deduction rather than a
    base-imponible expense rule. No :class:`SpendingCategory` therefore warrants a
    per-comunidad deductibility variant today, so this resolver returns an empty
    mapping and every fact falls through to the state year profile. A future
    territorial-regime enrollment populates this mapping (grounded to its regime
    law) with no further architectural change.

    Returns:
        Mapping from :class:`CCAA` to a per-:class:`SpendingCategory` override
        profile mapping; empty until a territorial regime is enrolled.
    """
    selected = require_governed_fact_authority(authority, subject="Renta expense policy")
    declarations = renta_expense_policy_declarations(profile_year, authority=selected)
    if declarations.get("territorial_variant_state") != "empty":
        raise RentaValidationError("Renta expense territorial policy is not an empty catalogue")
    empty: dict[CCAA, Mapping[SpendingCategory, CategoryProfile]] = {}
    return MappingProxyType(empty)


def select_deductibility_profile(
    *,
    state_profile: CategoryProfile,
    region_override_profiles: Mapping[CCAA, CategoryProfile],
    context: RentaDeductibilityContext,
) -> CategoryProfile | None:
    """Select the applicable category profile, honouring territorial-regime overrides.

    ``region_override_profiles`` holds the per-:class:`CCAA` overrides declared for
    the fact's category (empty for the general state-law case). Selection:

    - no override for the category: return ``state_profile`` unchanged (general
      expense deductibility is state base-imponible law, invariant across comunidades);
    - the category carries an override but ``context.residence_ccaa is None``: return
      ``None`` (D4 fail-closed) so the caller refuses rather than silently choosing a
      base for an undeclared region;
    - the residence comunidad has an override: return that override profile;
    - the residence comunidad has no override (a different comunidad owns the regime):
      return ``state_profile`` (state law applies to this taxpayer's region).

    Returns:
        The selected :class:`CategoryProfile`, or ``None`` when a region override
        exists for the category but the residence comunidad is undeclared.
    """
    if not region_override_profiles:
        return state_profile
    if context.residence_ccaa is None:
        return None
    return region_override_profiles.get(context.residence_ccaa, state_profile)


def _evaluate_full_deductible_rule(
    _fact: RentaDeductibleExpenseFact,
    _rule: ProportionalityRule,
    _context: RentaDeductibilityContext,
    deductible_basis: Decimal,
) -> _RentaDeductibilityDecision:
    return _RentaDeductibilityDecision(
        status=RentaDeductibilityStatus.ELIGIBLE,
        reason="deductible",
        deductible_amount=deductible_basis,
        applied_ratio=Decimal("1"),
        statutory_cap_applied=None,
    )


def _evaluate_fixed_percentage_rule(
    fact: RentaDeductibleExpenseFact,
    _rule: ProportionalityRule,
    _context: RentaDeductibilityContext,
    deductible_basis: Decimal,
) -> _RentaDeductibilityDecision:
    fixed_pct = _rule.fixed_pct
    if fixed_pct is None:
        raise RentaValidationError(
            f"proportionality rule for {fact.category.value!r} declares a fixed percentage kind without a rate",
        )
    return _RentaDeductibilityDecision(
        status=RentaDeductibilityStatus.ELIGIBLE,
        reason="deductible",
        deductible_amount=deductible_basis * fixed_pct,
        applied_ratio=fixed_pct,
        statutory_cap_applied=None,
    )


def _evaluate_usage_ratio_rule(
    fact: RentaDeductibleExpenseFact,
    rule: ProportionalityRule,
    context: RentaDeductibilityContext,
    deductible_basis: Decimal,
) -> _RentaDeductibilityDecision:
    ratio = context.usage_ratios.get(fact.category)
    if ratio is None:
        return _refused("missing usage ratio")
    if rule.requires_ownership_share:
        # Manual práctico Renta: the expenses of a partly affected dwelling are
        # deductible in proportion to the affected part AND to the taxpayer's
        # ownership share of it. Assuming sole ownership would deduct the
        # co-owners' part.
        if context.ownership_share is None:
            return _refused(
                "missing ownership share of the partly affected dwelling",
                RentaDeductibilityRefusal.MISSING_OWNERSHIP_SHARE,
            )
        ratio *= context.ownership_share
    return _RentaDeductibilityDecision(
        status=RentaDeductibilityStatus.ELIGIBLE,
        reason="deductible",
        deductible_amount=deductible_basis * ratio,
        applied_ratio=ratio,
        statutory_cap_applied=None,
    )


def _evaluate_statutory_cap_rule(
    _fact: RentaDeductibleExpenseFact,
    rule: ProportionalityRule,
    context: RentaDeductibilityContext,
    deductible_basis: Decimal,
) -> _RentaDeductibilityDecision:
    cap_applied = resolve_statutory_cap(rule=rule, context=context)
    if cap_applied is None:
        return _refused("missing statutory cap context")
    deductible_amount = min(deductible_basis, cap_applied)
    applied_ratio = Decimal("0") if deductible_basis == Decimal("0") else deductible_amount / deductible_basis
    return _RentaDeductibilityDecision(
        status=RentaDeductibilityStatus.ELIGIBLE,
        reason="deductible",
        deductible_amount=deductible_amount,
        applied_ratio=applied_ratio,
        statutory_cap_applied=cap_applied,
    )


def _evaluate_non_deductible_rule(
    _fact: RentaDeductibleExpenseFact,
    _rule: ProportionalityRule,
    _context: RentaDeductibilityContext,
    _deductible_basis: Decimal,
) -> _RentaDeductibilityDecision:
    return _RentaDeductibilityDecision(
        status=RentaDeductibilityStatus.INELIGIBLE,
        reason="non deductible category",
        deductible_amount=Decimal("0"),
        applied_ratio=Decimal("0"),
        statutory_cap_applied=None,
    )


def _evaluate_exclusive_use_rule(
    fact: RentaDeductibleExpenseFact,
    _rule: ProportionalityRule,
    _context: RentaDeductibilityContext,
    deductible_basis: Decimal,
) -> _RentaDeductibilityDecision:
    if fact.exclusive_business_use:
        # Exclusive use gates whether the cost is deductible, never what the
        # deductible cost is.  The basis excludes recoverable input IVA and
        # includes only the non-recoverable share (PGC NRV 12.ª).
        return _RentaDeductibilityDecision(
            status=RentaDeductibilityStatus.ELIGIBLE,
            reason="deductible",
            deductible_amount=deductible_basis,
            applied_ratio=Decimal("1"),
            statutory_cap_applied=None,
        )
    # An indivisible element admits no partial affectation (RIRPF art. 22.3),
    # so a shared-use row deducts nothing rather than its stated share.
    return _refused(
        "exclusive use not confirmed: the element is not affected when it also serves private needs",
        RentaDeductibilityRefusal.EXCLUSIVE_USE_REQUIRED,
    )


_RentaDeductibilityEvaluator = Callable[
    [RentaDeductibleExpenseFact, ProportionalityRule, RentaDeductibilityContext, Decimal],
    _RentaDeductibilityDecision,
]


def _evaluator_for_proportionality_kind(
    kind: ProportionalityKind,
) -> _RentaDeductibilityEvaluator | None:
    """Route a projected kind through its registry-declared evaluator role."""
    if kind.is_full_deductible:
        return _evaluate_full_deductible_rule
    if kind.requires_fixed_pct:
        return _evaluate_fixed_percentage_rule
    if kind.is_usage_ratio:
        return _evaluate_usage_ratio_rule
    if kind.is_statutory_cap:
        return _evaluate_statutory_cap_rule
    if kind.is_non_deductible:
        return _evaluate_non_deductible_rule
    if kind.requires_exclusive_use:
        return _evaluate_exclusive_use_rule
    return None


def evaluate_renta_deductibility(
    fact: RentaDeductibleExpenseFact,
    profile: CategoryProfile,
    context: RentaDeductibilityContext,
    *,
    authority: GovernedFactSource | None = None,
) -> RentaDeductibilityResult:
    """Evaluate one classified ledger fact and return a :class:`RentaDeductibilityResult`.

    ``deductible_basis`` (see :func:`_deductible_basis_amount`) folds in the
    non-deductible-for-IVA-purposes share of the fact's input IVA when
    ``context.iva_deduction_ratio`` states it, so an exempt or prorrata-rationed
    activity does not lose that real cost.
    """
    if profile.category != fact.category:
        raise RentaValidationError(
            f"profile category {profile.category.value!r} does not match fact category {fact.category.value!r}",
        )
    selected = require_governed_fact_authority(authority, subject="Renta deductibility result")
    rule = profile.proportionality
    deductible_basis = _deductible_basis_amount(fact, context)
    evaluator = _evaluator_for_proportionality_kind(rule.kind)
    if evaluator is None:  # pragma: no cover - closed enum exhaustiveness guard
        raise RentaValidationError(f"unsupported proportionality kind: {rule.kind.value}")
    decision = evaluator(fact, rule, context, deductible_basis)

    signed_deductible = decision.deductible_amount * fact.sign
    signed_non_deductible = (fact.gross_amount - decision.deductible_amount) * fact.sign
    return create_renta_deductibility_result(
        authority=selected,
        transaction_id=fact.transaction_id,
        invoice_id=fact.invoice_id,
        category=fact.category,
        category_family=family_for(fact.category, authority=selected),
        profile_year=context.profile_year,
        proportionality_kind=rule.kind,
        status=decision.status,
        reason=decision.reason,
        refusal=decision.refusal,
        gross_amount=fact.gross_amount * fact.sign,
        deductible_amount=signed_deductible,
        non_deductible_amount=signed_non_deductible,
        applied_ratio=decision.applied_ratio,
        statutory_cap_applied=decision.statutory_cap_applied,
        legal_references=rule.citations,
    )


def _deductible_basis_amount(fact: RentaDeductibleExpenseFact, context: RentaDeductibilityContext) -> Decimal:
    """Return the IRPF-deductible cost basis, joining non-deductible input IVA to it.

    Uses the net-of-IVA ``taxable_base`` when known, falling back to
    ``gross_amount`` (already IVA-inclusive) when no invoice evidence split it.
    When the fact carries both a ``taxable_base`` and an ``iva_amount``, and
    ``context.iva_deduction_ratio`` states the activity's IVA-deduction
    percentage, the portion of ``iva_amount`` the activity has no right to deduct
    (PGC NRV 12.ª) joins the base as real acquisition cost. A ``None`` ratio (not
    yet evaluated) or a missing ``iva_amount`` leaves the base untouched, matching
    the historic behaviour.
    """
    base = fact.taxable_base if fact.taxable_base is not None else fact.gross_amount
    if fact.taxable_base is not None:
        base += fact.recargo_amount or Decimal("0")
    if fact.taxable_base is None or fact.iva_amount is None or context.iva_deduction_ratio is None:
        return base
    non_deductible_iva = fact.iva_amount * (Decimal("1") - context.iva_deduction_ratio)
    return base + non_deductible_iva


def build_renta_deductible_expense_observation(
    fact: RentaDeductibleExpenseFact,
    result: RentaDeductibilityResult,
    *,
    tax_year: int,
    imputed_on: date | None = None,
    authority: GovernedFactSource | None = None,
) -> RentaDeductibleExpenseObservation:
    """Build a first-slice Modelo 100 observation from an eligible result.

    ``imputed_on`` is the date the taxpayer's imputation criterion places the
    fact on, when it was consulted; otherwise the fact's own filing date stands.

    Returns:
        A :class:`RentaDeductibleExpenseObservation` ready for filing assembly.
    """
    if result.status is not RentaDeductibilityStatus.ELIGIBLE:
        raise RentaValidationError(f"ineligible deductibility result cannot become an observation: {result.reason}")
    if fact.category != result.category:
        raise RentaValidationError("fact and result categories must match")
    filing_date = fact.filing_date if imputed_on is None else imputed_on
    if not Period.from_year_and_code(tax_year, "0A").contains(filing_date):
        raise RentaValidationError("fact filing date falls outside the requested tax year")
    selected = require_governed_fact_authority(authority, subject="Renta expense observation")
    flow = fact.regularization_flow
    if flow is None:
        target_casilla_id = renta_first_slice_expense_routing(
            effective_date=filing_date,
            authority=selected,
        ).get(fact.category)
    else:
        if fact.regularized_year is not None and fact.regularized_year >= tax_year:
            raise RentaValidationError(
                f"a regularisation paid or refunded in {tax_year} must settle an earlier ejercicio, "
                f"not {fact.regularized_year}"
            )
        target_casilla_id = renta_first_slice_regularization_routing(
            effective_date=filing_date,
            authority=selected,
        ).get((fact.category, flow))
        if target_casilla_id is None:
            raise RentaRegularizationUnroutedError(
                f"the {tax_year} edition gives no box to a regularisation of category {fact.category.value!r}"
            )
    if target_casilla_id is None:
        raise RentaValidationError(f"category {fact.category.value!r} is outside the first Renta expense slice")
    invoice_status = (
        RentaInvoiceEvidenceStatus.LINKED if fact.invoice_id is not None else RentaInvoiceEvidenceStatus.NONE
    )
    reconciliation_status = (
        RentaReconciliationStatus.LINKED_INVOICE
        if fact.invoice_id is not None
        else RentaReconciliationStatus.TRANSACTION_ONLY
    )
    return create_renta_deductible_expense_observation(
        authority=selected,
        observation_id=_observation_id(fact),
        tax_year=tax_year,
        activity_key=fact.activity_key,
        target_casilla_id=target_casilla_id,
        transaction_id=fact.transaction_id,
        invoice_id=fact.invoice_id,
        catalogue_id=fact.catalogue_id,
        operation_date=fact.operation_date,
        invoice_issue_date=fact.invoice_issue_date,
        posting_date=fact.posting_date,
        payment_date=fact.payment_date,
        filing_date=filing_date,
        gross_amount=result.gross_amount,
        taxable_base=fact.taxable_base * fact.sign if fact.taxable_base is not None else None,
        iva_amount=fact.iva_amount * fact.sign if fact.iva_amount is not None else None,
        deductible_amount=result.deductible_amount,
        non_deductible_amount=result.non_deductible_amount,
        direction=fact.direction,
        sign=fact.sign,
        category=fact.category,
        category_family=result.category_family,
        profile_year=result.profile_year,
        proportionality_kind=result.proportionality_kind,
        applied_ratio=result.applied_ratio,
        invoice_evidence_status=invoice_status,
        reconciliation_status=reconciliation_status,
        legal_references=result.legal_references,
        regularized_year=fact.regularized_year,
    )


def resolve_statutory_cap(
    *,
    rule: ProportionalityRule,
    context: RentaDeductibilityContext,
) -> Decimal | None:
    """Resolve the statutory cap of a proportionality rule, or None when none applies."""
    if rule.statutory_cap_eur is not None or rule.statutory_cap_schedule:
        return _resolve_fixed_statutory_cap(rule, context=context)
    if rule.statutory_cap_eur_per_day is not None:
        return _resolve_daily_statutory_cap(rule, context=context)
    if rule.statutory_cap_variants:
        return _resolve_variant_statutory_cap(rule, context=context)
    return None


def _resolve_fixed_statutory_cap(
    rule: ProportionalityRule,
    *,
    context: RentaDeductibilityContext,
) -> Decimal | None:
    amount = rule.cap_amount_for_year(context.profile_year)
    if amount is None:
        return None
    if rule.statutory_cap_period is not None and rule.statutory_cap_period.is_per_person:
        return amount * Decimal(context.statutory_cap_person_count)
    return amount


def _resolve_daily_statutory_cap(
    rule: ProportionalityRule,
    *,
    context: RentaDeductibilityContext,
) -> Decimal | None:
    amount = rule.statutory_cap_eur_per_day
    if amount is None:
        return None
    return amount * _statutory_cap_days(context)


def _statutory_cap_days(context: RentaDeductibilityContext) -> Decimal:
    """Return the days a daily cap covers; one ledger row is one day's expense when no caller says otherwise.

    A dieta is an expense of one day, so a row the ledger records on one date
    claims that date's limit. :func:`statutory_cap_trims` then holds every row
    of the same date to one day's limit together.
    """
    return context.statutory_cap_days if context.statutory_cap_days is not None else Decimal("1")


def _daily_variant_amount(rule: ProportionalityRule, context: RentaDeductibilityContext) -> Decimal | None:
    """Return the per-day amount of the selected daily variant, or of the lowest one when none is selected.

    The ledger records no fact that tells a meal with an overnight stay from one
    without. The lower limb is what the regulation grants absent that fact, so
    an unselected variant deducts the lower daily amount rather than refusing
    every row or assuming the higher one.
    """
    daily = {
        variant.id: variant.statutory_cap_eur_per_day
        for variant in rule.statutory_cap_variants
        if variant.statutory_cap_eur_per_day is not None
    }
    if context.statutory_cap_variant_id is not None:
        return daily.get(context.statutory_cap_variant_id)
    return min(daily.values(), default=None)


def _resolve_variant_statutory_cap(
    rule: ProportionalityRule,
    *,
    context: RentaDeductibilityContext,
) -> Decimal | None:
    annual = [variant for variant in rule.statutory_cap_variants if not variant.is_per_day]
    if annual:
        return _resolve_annual_variant_cap(annual, context=context)
    per_day = _daily_variant_amount(rule, context)
    if per_day is None:
        return None
    return per_day * _statutory_cap_days(context)


def _resolve_annual_variant_cap(
    variants: Sequence[StatutoryCapVariant],
    *,
    context: RentaDeductibilityContext,
) -> Decimal | None:
    """Sum an annual per-person cap across the populations each variant governs.

    Unlike a daily variant set, where one condition selects one amount, an annual
    per-person set applies EVERY variant at once to its own share of the insured
    persons: LIRPF art. 30.2.5.a allows 500 for each ordinary person AND 1.500 for
    each person with discapacidad in the same return.

    Returns:
        The summed cap, or ``None`` when no population has been counted -- absence of
        counts is unknown, not zero, and returning zero would cap the deduction at
        nothing.
    """
    counts = context.statutory_cap_variant_person_counts
    if not counts:
        # Nothing is known about which persons meet the condition the higher limb
        # requires. The ordinary limit is what the article grants absent that
        # condition, so the conservative limb applies to the persons we do know
        # about. This reproduces the behaviour that shipped before the second limb
        # existed, so an uninformed caller is never worse off than it was, while a
        # caller that supplies the counts gets the lawful sum.
        lowest = min(
            (variant.statutory_cap_eur for variant in variants if variant.statutory_cap_eur is not None),
            default=None,
        )
        if lowest is None:
            return None
        return lowest * Decimal(context.statutory_cap_person_count)
    declared = {variant.id for variant in variants}
    unknown = sorted(set(counts) - declared)
    if unknown:
        raise RentaValidationError(
            f"statutory cap variant person counts name variants the rule does not declare: {unknown}",
        )
    total = Decimal("0")
    for variant in variants:
        amount = variant.statutory_cap_eur
        if amount is None:
            return None
        total += amount * Decimal(counts.get(variant.id, 0))
    return total


@dataclass(frozen=True, slots=True)
class StatutoryCapClaim:
    """One evaluated row's claim on a statutory cap that binds several rows together.

    Attributes:
        claim_id: The caller's identity for the row, returned by
            :func:`statutory_cap_trims`.
        transaction_id: The ledger transaction the row comes from.
        category: The row's spending category.
        imputed_on: The date the taxpayer's imputation criterion places the row on,
            which decides the ejercicio an annual cap counts it in.
        incurred_on: The day the expense happened, which decides the day a daily
            cap counts it on whenever it was paid or imputed.
        deductible_amount: The signed amount the row's own rule deducted.
    """

    claim_id: str
    transaction_id: str
    category: SpendingCategory
    imputed_on: date
    incurred_on: date
    deductible_amount: Decimal


def statutory_cap_trims(
    claims: Sequence[StatutoryCapClaim],
    *,
    profiles: Mapping[SpendingCategory, CategoryProfile],
    context: RentaDeductibilityContext,
) -> Mapping[str, Decimal]:
    """Hold rows that share one statutory cap to that cap together.

    :func:`evaluate_renta_deductibility` caps each row on its own, but the law
    caps a total: the seguro de enfermedad and mutualidad limits per year and the
    dieta limits per day. Several rows each below the cap can exceed
    it together, so the rows of each cap are summed in date order and the
    excess is removed from the latest rows first.

    Args:
        claims: The eligible rows of categories whose rule carries a cap.
            Rows of other categories are ignored.
        profiles: The category profiles of the filing year.
        context: The deductibility context the rows were evaluated under.

    Returns:
        The reduced deductible amount of each row the cap trims, keyed by
        :attr:`StatutoryCapClaim.claim_id`. A row the cap leaves whole is absent.
    """
    groups: dict[tuple[str, int | date], list[StatutoryCapClaim]] = {}
    limits: dict[tuple[str, int | date], Decimal] = {}
    for claim in claims:
        profile = profiles.get(claim.category)
        if profile is None or claim.transaction_id in context.register_owned_transaction_ids:
            continue
        keyed = _statutory_cap_group(profile.proportionality, claim, context=context)
        if keyed is None:
            continue
        key, limit = keyed
        groups.setdefault(key, []).append(claim)
        limits[key] = limit
    trims: dict[str, Decimal] = {}
    for key, members in groups.items():
        ordered = sorted(members, key=lambda member: (member.imputed_on, member.claim_id))
        excess = sum((member.deductible_amount for member in ordered), Decimal("0")) - limits[key]
        for member in reversed(ordered):
            if excess <= Decimal("0"):
                break
            if member.deductible_amount <= Decimal("0"):
                continue
            cut = min(member.deductible_amount, excess)
            trims[member.claim_id] = member.deductible_amount - cut
            excess -= cut
    return MappingProxyType(trims)


def _statutory_cap_group(
    rule: ProportionalityRule,
    claim: StatutoryCapClaim,
    *,
    context: RentaDeductibilityContext,
) -> tuple[tuple[str, int | date], Decimal] | None:
    """Return the cap a row's claim counts against, and that cap's limit."""
    if not rule.kind.is_statutory_cap:
        return None
    one_day = context.model_copy(update={"statutory_cap_days": None})
    if rule.statutory_cap_eur_per_day is not None or any(variant.is_per_day for variant in rule.statutory_cap_variants):
        daily = resolve_statutory_cap(rule=rule, context=one_day)
        return None if daily is None else ((claim.category.value, claim.incurred_on), daily)
    annual = resolve_statutory_cap(rule=rule, context=context)
    return None if annual is None else ((claim.category.value, claim.imputed_on.year), annual)


def _observation_id(fact: RentaDeductibleExpenseFact) -> str:
    if fact.invoice_id is None:
        return f"renta-expense:{fact.catalogue_id}:{fact.transaction_id}"
    return f"renta-expense:{fact.catalogue_id}:{fact.transaction_id}:{fact.invoice_id}"


_REGULARIZATION_REFUND_DIRECTIONS = frozenset(
    {RentaExpenseDirection.REGULARIZATION_REFUND, RentaExpenseDirection.REGULARIZATION_REFUND_EXCESS}
)


def _require_decimal(value: object, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, Decimal) or not value.is_finite():
        raise RentaValidationError(f"{field_name} must be a finite Decimal")


__all__ = [
    "RentaDeductibilityContext",
    "RentaDeductibilityRefusal",
    "RentaDeductibilityResult",
    "RentaDeductibilityStatus",
    "RentaDeductibleExpenseFact",
    "RentaDeductibleExpenseObservation",
    "RentaExpenseDirection",
    "RentaInvoiceEvidenceStatus",
    "RentaReconciliationStatus",
    "StatutoryCapClaim",
    "build_renta_deductible_expense_observation",
    "create_renta_deductibility_result",
    "create_renta_deductible_expense_observation",
    "evaluate_renta_deductibility",
    "load_renta_deductibility_result",
    "load_renta_deductibility_result_json",
    "load_renta_deductible_expense_observation",
    "load_renta_deductible_expense_observation_json",
    "normalize_spending_category",
    "renta_first_slice_expense_routing",
    "renta_first_slice_regularization_routing",
    "renta_observation_defaults",
    "resolve_region_category_profiles",
    "select_deductibility_profile",
    "split_regularization_refund",
    "statutory_cap_trims",
    "validate_renta_deductibility_result",
    "validate_renta_deductible_expense_observation",
]
