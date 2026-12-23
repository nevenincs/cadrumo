"""Typed rows and refusals of the Renta activity-income ledger projection.

These are the shapes the income aggregation emits: the eligible-row observation,
the traceable exclusion with its reasons, the income an activity narrowing kept
out and the accrued-but-unpaid invoice remainder. The projection mechanics that
produce them live in :mod:`~.renta_income_ledger`.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, model_validator

from ...core.aggregation import LedgerIncomeGrounding, LedgerWithholdingDerivation
from ...core.casilla_id import CasillaId
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.prose_elision import IssueDetail
from ...domain.invoices.models import Invoice
from . import renta_income_evidence, shared_issue_reasons
from .named_movement import LedgerRowIssueFacts
from .renta_imputation import ImputationUnresolved


class RentaIncomeLedgerAggregationIssueReason(StrEnum):
    """Machine-readable reasons why a ledger row did not produce an income observation.

    Every member here EXCLUDES a row. A receipt of an invoice that cannot
    supply its base is declarable but ungrounded: it still contributes, so it
    is reported through the
    :class:`~cadrumo.core.aggregation.LedgerIncomeGrounding` marker on the
    observation and not here. A receipt that names no invoice and states no
    base is incomplete, and is left out as it is of the IVA return.
    """

    UNSUPPORTED_DIRECTION = shared_issue_reasons.UNSUPPORTED_DIRECTION
    UNSUPPORTED_CURRENCY = shared_issue_reasons.UNSUPPORTED_CURRENCY
    UNCLASSIFIED_BUSINESS_STATE = shared_issue_reasons.UNCLASSIFIED_BUSINESS_STATE
    PERSONAL_TRANSACTION = shared_issue_reasons.PERSONAL_TRANSACTION
    OUTSIDE_PERIOD = shared_issue_reasons.OUTSIDE_PERIOD
    UNSUPPORTED_PERIOD = "unsupported_period"
    # Nómina / trabajo entries belong to a separate income category and must
    # not feed an activity-income target.
    TRABAJO_INCOME = "trabajo_income"
    # RIRPF art. 7 cannot place the row: no criterion, no accrual date, or a
    # criterion change that would compute it nowhere. The row enters no box.
    IMPUTATION_UNRESOLVED = "imputation_unresolved"
    MISSING_TAXABLE_BASE = shared_issue_reasons.MISSING_TAXABLE_BASE
    UNCATEGORISED_MOVEMENT = shared_issue_reasons.UNCATEGORISED_MOVEMENT
    INCONSISTENT_AMOUNTS = shared_issue_reasons.INCONSISTENT_AMOUNTS
    # The income is dated before the activity the return declares had started.
    BEFORE_ACTIVITY_START = "before_activity_start"


_DERIVED_WITHHOLDING_MARKERS: frozenset[LedgerWithholdingDerivation] = frozenset(
    {
        LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE,
        LedgerWithholdingDerivation.ALLOCATED_ON_PART_PAYMENT,
        LedgerWithholdingDerivation.PAID_AFTER_CUT_OFF,
        LedgerWithholdingDerivation.RENTAL_ACTIVITY_COMPONENT,
        LedgerWithholdingDerivation.INFERRED_FROM_DECLARED_CUOTA,
        LedgerWithholdingDerivation.INFERRED_FROM_CATEGORY_ZERO_CUOTA,
    },
)
"""The markers that assert a real derived figure, so a zero beside one is a defect."""


#: The traceable-exclusion ``detail`` annotation: elides rather than refusing.
#:
#: These issues explain why a ledger row was excluded, so refusing one over its
#: length would drop the explanation for the exclusion AND fail the aggregation
#: that produced it -- a silent under-declaration dressed as a validation error.
#: Shortening the sentence is strictly the lesser loss.


#: Why a receipt, rather than an invoice or a correction, is placed in no ejercicio whatever criterion is declared.
#: Each has a sentence of its own in the catalogue.
RECEIPT_UNPLACED_CAUSES: frozenset[ImputationUnresolved] = frozenset(
    {
        ImputationUnresolved.ACCRUAL_CONFLICT,
        ImputationUnresolved.ACCRUAL_UNKNOWN,
        ImputationUnresolved.CAPITAL_SUBSIDY_SCHEDULE_UNKNOWN,
        ImputationUnresolved.ELECTION_NOT_OPEN,
        ImputationUnresolved.OVERPAID_INVOICE,
        ImputationUnresolved.RECTIFICATIVA_WITH_RECEIPT,
        ImputationUnresolved.UNCOMPUTED_ACROSS_CHANGE,
    }
)


class RentaIncomeLedgerAggregationIssue(LedgerRowIssueFacts):
    """Traceable exclusion emitted while aggregating income ledger rows."""

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: TransactionId
    reason: RentaIncomeLedgerAggregationIssueReason
    detail: IssueDetail
    unplaced_by: ImputationUnresolved | None = None

    @model_validator(mode="after")
    def _cause_has_a_sentence(self) -> Self:
        if self.unplaced_by not in {None, ImputationUnresolved.CRITERION_UNSETTLED, *RECEIPT_UNPLACED_CAUSES}:
            raise ValueError("an income receipt cannot be unplaced for this cause")
        return self


class RentaIncomeObservation(BaseModel):
    """One eligible INCOMING professional-income ledger row.

    Carries the typed gross amount and the target casilla id it feeds. The
    domain registry resolver matches ``target_casilla_id`` against the binding
    selector and sums ``gross_amount`` (or ``taxable_base_amount``) across
    all observations for that casilla depending on the declared fact.

    ``taxable_base_amount`` is the IVA-exclusive base imponible from the
    original invoice (``transaction.taxable_base``).  It feeds the
    ``taxable_base_sum`` fact path used by the rendimiento-neto binding
    (casilla 03).  ``None`` when the transaction carries no explicit
    ``taxable_base``.

    ``grounding`` states which of those two states the row is in, as a fact
    rather than a nullness heuristic every consumer re-derives. A
    ``CASH_FALLBACK`` row declares no invoice substrate, so the only measure
    available is the raw bank-credited amount — net of any retención
    practicada and possibly IVA-inclusive. It is therefore NOT ingresos
    íntegros: the ``ingresos_integros_sum`` fact folds that cash in anyway
    (deliberately — dropping the row would under-declare by its whole value,
    strictly worse) while ``taxable_base_sum`` contributes nothing for it.
    Both are surfaced as a non-blocking advisory rather than being silently
    absorbed; the marker is what the advisory, the evidence bundle, and the
    tests key on.

    ``source_jurisdiction`` propagates the per-transaction ISO 3166-1
    alpha-2 source-jurisdiction provenance from the originating ledger
    row.  LIRPF Art. 8 establishes the universal-base presumption for
    Spanish residents, so the selected income targets aggregate ALL source
    jurisdictions into the same base — the field is preserved for audit and for
    downstream IRNR / Beckham engines that read foreign-source rows.
    """

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: TransactionId
    target_casilla_id: CasillaId
    gross_amount: Decimal = Field(ge=Decimal("0"))
    taxable_base_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    withheld_amount: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    withheld_derivation: LedgerWithholdingDerivation
    filing_date: date
    source_jurisdiction: str | None = None
    grounding: LedgerIncomeGrounding
    sales_invoice_refusal: renta_income_evidence.SalesInvoiceEvidenceRefusal | None = None

    @model_validator(mode="after")
    def _grounding_matches_declared_base(self) -> Self:
        """Keep the marker and the base it describes from drifting apart.

        The marker is the authority every consumer reads, so a row claiming
        ``SUBSTRATE_DECLARED`` with no base (or ``CASH_FALLBACK`` while
        carrying one) would send the advisory and the aggregation to different
        conclusions about the same row. Refusing the pair here means no
        consumer has to re-check it.
        """
        declared = self.taxable_base_amount is not None
        expected = LedgerIncomeGrounding.SUBSTRATE_DECLARED if declared else LedgerIncomeGrounding.CASH_FALLBACK
        if self.grounding is not expected:
            raise ValueError(
                f"grounding {self.grounding.value!r} contradicts taxable_base_amount="
                f"{self.taxable_base_amount!r}; expected {expected.value!r}",
            )
        return self

    @model_validator(mode="after")
    def _withheld_derivation_matches_the_figure(self) -> Self:
        """Refuse a marker that contradicts the figure beside it.

        The marker exists so a zero can be read: a refused inference and a
        genuine nothing-withheld are both ``Decimal("0")`` and mean opposite
        things. An inference marker sitting on no figure, and a refusal
        carrying the very figure it refused, would destroy that, so both are
        refused here rather than trusted at each consumer.
        """
        if self.withheld_derivation in _DERIVED_WITHHOLDING_MARKERS and self.withheld_amount <= Decimal("0"):
            raise ValueError(
                f"withheld_derivation {self.withheld_derivation.value!r} claims a derived figure "
                f"but withheld_amount is {self.withheld_amount}",
            )
        if (
            self.withheld_derivation is LedgerWithholdingDerivation.REFUSED_ABOVE_SUPPORTED_RATE
            and self.withheld_amount != Decimal("0")
        ):
            raise ValueError(
                "a refused withholding inference must not carry the figure it refused; "
                f"withheld_amount is {self.withheld_amount}",
            )
        return self


class UnadmittedActivityIncome(BaseModel):
    """Eligible income an activity narrowing kept out of the target casilla.

    The measurable half of a silence. A casilla fed by an activity-narrowed
    aggregation resolves to zero in two indistinguishable situations: the
    taxpayer genuinely earned nothing that the casilla covers, and the taxpayer
    earned something whose activity nobody ever declared. The computed value is
    the same zero in both, so the difference has to be carried alongside it.

    ``any_activity_declared`` is what separates them, and it is a PREDICATE over
    the excluded rows rather than a copy of any activity code: a row asserting
    some other activity is a positive answer -- the box is correctly empty and
    the operator has spoken -- while a row asserting none leaves the question
    open. Deliberately not a code, both because no code would be the right one to
    name and because the activity type has exactly one stored home.

    ``income_total`` is measured with :func:`_computable_income_amount`, the same
    fact the admitted rows fold through, so the figure an advisory quotes is on
    the same footing as the figure in the box it is quoted against.
    """

    model_config = STRICT_FROZEN_CONFIG

    target_casilla_id: CasillaId
    """The casilla the narrowing was guarding, named even when nothing was excluded.

    Carried here rather than recovered from the fold, because the fold is EMPTY
    in exactly the situation that matters: a casilla that admitted nothing has no
    key in ``casilla_values``, so a consumer reading the fold alone cannot name
    the box it is reasoning about.
    """
    row_count: int = Field(default=0, ge=0)
    income_total: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    any_activity_declared: bool = False
    """Whether ANY excluded row named an activity, without saying which.

    A predicate rather than the activity type itself, deliberately: the
    single-home gate refuses a class-body annotation naming that type, because
    the accepted design puts the value on a per-activity profile row and has the
    transaction carry a reference. A bool cannot become a second home for the
    fact.

    It is also NARROWER than the enum it stands in for, and this is the site
    that will be wrong first if that ever matters. It can answer "was anything
    declared" and never "was something else declared", so a future advisory
    needing to distinguish a third activity kind here cannot be built on it and
    should not widen it -- by then the profile row is the right source.
    """


class CollectionExchangeGain(BaseModel):
    """A collection's exchange gain, as the income it is in the box of the activity's income."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: str
    target_casilla_id: CasillaId
    gain: Decimal = Field(gt=Decimal("0"))

    @property
    def transaction_id(self) -> str:
        """Name the row by its invoice, which the receipts it was gained on may share."""
        return f"invoice:{self.invoice_id}"

    @property
    def gross_amount(self) -> Decimal:
        """Return the gain."""
        return self.gain

    @property
    def taxable_base_amount(self) -> Decimal:
        """Return the gain, which bears no IVA."""
        return self.gain

    @property
    def withheld_amount(self) -> Decimal:
        """Return zero: the payer withholds on the invoice, not on what its currency gained."""
        return Decimal("0")

    @property
    def withheld_derivation(self) -> LedgerWithholdingDerivation:
        """Say nothing enters the credit from this row."""
        return LedgerWithholdingDerivation.NONE_WITHHELD

    @property
    def grounding(self) -> LedgerIncomeGrounding:
        """Say the figure rests on the invoice's declared value."""
        return LedgerIncomeGrounding.SUBSTRATE_DECLARED


class RectificativaCorrection(BaseModel):
    """What a factura rectificativa takes off the income of the invoice it corrects, in the same year.

    The invoice holds the correction as a magnitude with its direction in the class, so
    the sign enters here and the folds that sum a row's figures net it like any other.
    It reduces the year's income whatever became of the refund: under accrual the income
    moved when the operation was corrected, not when the money went back.
    """

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: str
    invoice_number: str
    target_casilla_id: CasillaId
    reduction: Decimal = Field(gt=Decimal("0"))

    @property
    def transaction_id(self) -> str:
        """Name the row by its invoice; a correction need have no ledger row."""
        return f"invoice:{self.invoice_id}"

    @property
    def gross_amount(self) -> Decimal:
        """Return the base taken off the income."""
        return -self.reduction

    @property
    def taxable_base_amount(self) -> Decimal:
        """Return the base taken off the income."""
        return -self.reduction

    @property
    def withheld_amount(self) -> Decimal:
        """Return zero: a correction stating a retencion is refused before it gets here."""
        return Decimal("0")

    @property
    def withheld_derivation(self) -> LedgerWithholdingDerivation:
        """Say nothing enters the credit from this row."""
        return LedgerWithholdingDerivation.NONE_WITHHELD

    @property
    def grounding(self) -> LedgerIncomeGrounding:
        """Say the figure rests on a declared base."""
        return LedgerIncomeGrounding.SUBSTRATE_DECLARED


class CollectionExchangeDifference(BaseModel):
    """What collecting an invoice stated in a foreign currency gained or lost on its devengo value, in EUR.

    The invoice's income is its EUR value at the devengo rate (LIVA art. 79.Once);
    the receipts that settle it reach the bank at another rate. The difference is a
    gain (positive) or loss of the activity in its own right (LIRPF art. 28.1 and
    LIS art. 10.3, PGC NRV 11.a), not part of the invoice's income nor an
    overpayment of it. It is imputed when the invoice is collected (LIRPF art.
    14.2.e), so ``collected_on`` is the day of the receipt that completes it.
    ``counted`` is false for an activity whose instalment takes a share of its
    volume of income and not of its yield (RIRPF art. 110.1.c): the difference then
    enters no box of that declaration.
    """

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: str
    invoice_number: str
    amount_eur: Decimal
    transaction_ids: tuple[str, ...]
    collected_on: date
    counted: bool = True


class InvoiceIssuedBeforeActivity(BaseModel):
    """An issued invoice left out because it accrued before the activity started, as a person knows it."""

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: str
    number: str
    counterparty: str
    on: date
    total: Decimal
    currency: str

    @classmethod
    def of(cls, invoice: Invoice) -> Self:
        """Name ``invoice`` by its number, counterparty, issue date and total."""
        return cls(
            invoice_id=invoice.invoice_id,
            number=invoice.invoice_number,
            counterparty=invoice.counterparty_name,
            on=invoice.issued_at,
            total=invoice.grand_total,
            currency=str(invoice.currency),
        )


class AccruedUnpaidIncome(BaseModel):
    """The part of an issued invoice accruing in the window that no receipt has settled.

    Income under accrual whether or not it is collected, so a part-paid invoice
    counts wholly in its accrual year: its receipts carry their share and this the
    rest. It carries no withholding: the right to deduct one arises only on payment
    (RIRPF art. 78.1; TEAC 00/03187/2011), so what the invoice states on the unpaid
    part is held in ``withholding_unpaid`` and reported.
    """

    model_config = STRICT_FROZEN_CONFIG

    invoice_id: str
    target_casilla_id: CasillaId
    base: Decimal
    withholding_unpaid: Decimal = Decimal("0")

    @property
    def transaction_id(self) -> str:
        """Name the income row by its invoice; an unpaid invoice has no ledger row."""
        return f"invoice:{self.invoice_id}"

    @property
    def gross_amount(self) -> Decimal:
        """Return the IVA-exclusive base, the income the invoice accrues."""
        return self.base

    @property
    def taxable_base_amount(self) -> Decimal:
        """Return the invoice base."""
        return self.base

    @property
    def withheld_amount(self) -> Decimal:
        """Return zero: nothing is deductible before payment."""
        return Decimal("0")

    @property
    def withheld_derivation(self) -> LedgerWithholdingDerivation:
        """Say nothing enters the credit from this row."""
        return LedgerWithholdingDerivation.NONE_WITHHELD

    @property
    def grounding(self) -> LedgerIncomeGrounding:
        """Say the figure rests on a declared base."""
        return LedgerIncomeGrounding.SUBSTRATE_DECLARED
