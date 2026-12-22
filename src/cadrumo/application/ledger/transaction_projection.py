"""Closed registered-operation projections of canonical ledger read facts."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Final, Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.i18n.render import tr
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.form_codes import require_form_width_for
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.gross_validation import GROSS_REFUSAL_GUIDANCE_LOCALE_KEYS
from ...domain.transactions.own_accounts import OwnAccountId
from ..review.filter import LedgerReviewStatus
from .entry_option_families import LEDGER_LINK_FIELDS, LedgerLinkFieldProjection, served_link_fields
from .linked_invoice_classification import LinkedInvoiceClassification, LinkedInvoiceClassificationCause
from .models import LedgerAmountInconsistencyPayload, LedgerTransactionPayload

type LedgerReasonSource = Literal["none", "stated", "command"]
"""Whose words a row's classification reason is: nobody's, the person's own, or a command's name."""

_COMMAND_REASON_PREFIX: Final = "aeat app ledger"
"""How every command that records a classification without a stated reason names itself."""

COMMAND_REASON_WORDS_LOCALE_KEY: Final = "application.ledger.reason.served.command"
"""The word served in place of a command's name."""


def classification_reason_source(reason: str) -> LedgerReasonSource:
    """Say whose words a stored classification reason is.

    A classification written without a stated reason stores the name of the
    command that wrote it, so a reason that names one of the product's own
    commands is a machine source, never something a person wrote.
    """
    text = reason.strip()
    if not text:
        return "none"
    return "command" if text.startswith(_COMMAND_REASON_PREFIX) else "stated"


def classification_reason_words(source: LedgerReasonSource, language: OutputLanguage) -> str:
    """The word that stands for a machine source in ``language``; a person's words and none are served as stored."""
    return tr(COMMAND_REASON_WORDS_LOCALE_KEY, locale=language.value) if source == "command" else ""


class LedgerM210IncomeProjection(BaseModel):
    """Already-admitted M210 facts without frontend registry revalidation."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    official_tipo_renta_code: str = Field(min_length=1, max_length=16)
    gross_income_amount: str
    applicable_rate: str
    payer_mode: str
    payer_id: str | None
    asset_or_right_id: str | None

    @field_validator("gross_income_amount", "applicable_rate")
    @classmethod
    def _finite_decimal(cls, value: str) -> str:
        try:
            parsed = Decimal(value)
        except InvalidOperation:
            raise ValueError("income projection requires a finite decimal string") from None
        if not parsed.is_finite():
            raise ValueError("income projection requires a finite decimal string")
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate form-coded M210 tipo-de-renta width against ``authority``."""
        selected = require_explicit_authority(authority, subject="LedgerM210IncomeProjection")
        require_form_width_for(self.official_tipo_renta_code, "m210.tipo_renta_digits", authority=selected)
        return self


class LedgerTransactionLinkFieldProjection(LedgerLinkFieldProjection):
    """One link field of a row: the field, the served family its choices come from, its name, and the value stored."""

    value: str | None


class LedgerAmountInconsistencyProjection(BaseModel):
    """The mark of a movement whose own amounts disagree: the field to look at first, and why, in words.

    The ledger keeps the movement as it was written. ``guidance`` holds, for a
    caller that reads request fields, the sentences naming the fields and values
    that would explain the difference; it is empty where no field would.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    field: str = Field(min_length=1)
    words: str = Field(min_length=1)
    guidance: tuple[str, ...] = ()
    words_language: OutputLanguage

    @classmethod
    def from_payload(
        cls, payload: LedgerAmountInconsistencyPayload, *, language: OutputLanguage
    ) -> LedgerAmountInconsistencyProjection:
        """Say the stored mark in ``language``; every identifier in the guidance is an untranslated token."""
        return cls(
            field=payload.field,
            words=tr(payload.locale_key, locale=language.value, **payload.context),
            guidance=tuple(
                tr(locale_key, locale=language.value, **payload.context)
                for context_key, locale_key in GROSS_REFUSAL_GUIDANCE_LOCALE_KEYS.items()
                if bool(payload.context.get(context_key))
            ),
            words_language=language,
        )


class LedgerTransactionProjection(BaseModel):
    """The existing transaction payload with a strict JSON-stable M210 projection.

    Financial values are copied from canonical read facts, never recomputed.
    Domain reconstruction and registry validation remain inside the worker;
    frontends receive only the admitted display and audit facts.

    ``link_fields`` serves every link field of a row in form order, the stored
    value or ``None`` for each, so a frontend holds no field-to-family table; the
    three flat link fields carry the same values. The projection built from a
    payload names the fields in the language it is given.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: TransactionId
    date: str
    booked_date: str
    value_date: str | None
    operation_date: str | None = None
    accrual_date: str | None = None
    amount: str
    currency: str
    direction: str
    counterparty: str
    description: str
    statement_reference: str | None = None
    business_classification: str
    business_pct: str | None
    category_id: str | None
    taxable_base: str | None
    iva_rate: str | None
    iva_amount: str | None
    recargo_amount: str | None = None
    iva_category: str | None
    deduction_fact_kind: str | None = None
    investment_asset_id: str | None = None
    regularized_year: str | None = None
    counterparty_country: str | None
    counterparty_identification_state: str | None
    irpf_category: str | None
    m210_income_classification: LedgerM210IncomeProjection | None
    usage_ratio_id: str | None
    prorrata_reference: str | None
    arrendamiento_ref: str | None = None
    inmueble_ref: str | None = None
    gasto_capital_inmobiliario: str | None = None
    link_fields: tuple[LedgerTransactionLinkFieldProjection, ...] = ()
    purchase_invoice_evidence_id: str | None
    invoice_id: str | None
    attachment_ids: tuple[str, ...]
    notes: str
    lifecycle_state: str
    classified_by: str
    classification_decided_by: str
    """The stamp of whoever decided the classification.

    The person's own after a derivation worked figures out, which ``classified_by`` then names.
    """
    figures_derived: bool
    """Whether Cadrumo's derivation last wrote the base, rate and IVA, so they are calculated and not typed."""
    classified_at: str | None
    classification_reason: str
    classification_confidence: str | None
    source_jurisdiction: str | None
    value_in_eur: str | None
    fx_rate: str | None
    taxable_base_eur: str | None = None
    """The euro base a foreign-currency row declares for IVA, stated or derived."""
    iva_amount_eur: str | None = None
    """The euro cuota a foreign-currency row declares for IVA, stated or derived."""
    recargo_amount_eur: str | None = None
    """The euro recargo de equivalencia a foreign-currency row declares, when it carries one."""
    eur_figures_origin: str | None = None
    """``stated`` or ``derived_from_stored_rate``; ``None`` when the row holds no euro figures."""
    eur_figures_rate: str | None = None
    eur_figures_rate_date: str | None = None
    eur_figures_rate_source: str | None = None
    amount_inconsistency: LedgerAmountInconsistencyProjection | None = None
    """Set while the row's own amounts disagree; ``None`` when they agree or state too little to compare."""
    created_at: str
    modified_at: str

    @classmethod
    def from_payload(
        cls, payload: LedgerTransactionPayload, *, language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE
    ) -> LedgerTransactionProjection:
        """Copy the canonical JSON meaning, absence and decimal text kept; say the served words in ``language``."""
        stored = payload.model_dump(mode="json")
        if payload.amount_inconsistency is not None:
            stored["amount_inconsistency"] = LedgerAmountInconsistencyProjection.from_payload(
                payload.amount_inconsistency, language=language
            ).model_dump(mode="json")
        link_fields = [
            {**served.model_dump(mode="json"), "value": stored[spec.field]}
            for spec, served in zip(LEDGER_LINK_FIELDS, served_link_fields(language), strict=True)
        ]
        return cls.model_validate_json(json.dumps({**stored, "link_fields": link_fields}))


class LedgerMovementWithholdingProjection(BaseModel):
    """The retención a received invoice leaves on the movement that pays it.

    ``retencion`` is the euro amount the invoice recognises on this payment, as
    Modelo 111 and 115 count it; ``held_back`` names why it reaches no
    declaration, so a payment the declaration waits on is not read as a payment
    without retención. Exactly one of the two is set.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    invoice_id: str
    invoice_number: str
    modelo: str | None
    scheme: str | None
    retencion: str | None
    recognised_on: str | None
    held_back: str | None

    @model_validator(mode="after")
    def retencion_xor_held_back(self) -> LedgerMovementWithholdingProjection:
        """Refuse a row that is both a recognised retención and held back, or neither."""
        if (self.retencion is None) == (self.held_back is None):
            raise ValueError("a movement's withholding is either recognised or held back")
        return self


class LedgerLinkedInvoiceClassificationProjection(BaseModel):
    """What the invoice an unclassified movement is linked to says about its classification.

    ``offered`` is the classification the invoice implies, for the person to
    apply as an explicit change; ``None`` when the invoice implies none and
    ``cause`` says why the person classifies the movement.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    invoice_id: str
    invoice_number: str
    invoice_kind: InvoiceKind
    cause: LinkedInvoiceClassificationCause
    offered: BusinessClassification | None

    @classmethod
    def from_reading(cls, found: LinkedInvoiceClassification) -> LedgerLinkedInvoiceClassificationProjection:
        """Copy the ledger's reading of the linked invoice."""
        return cls(
            invoice_id=found.invoice_id,
            invoice_number=found.invoice_number,
            invoice_kind=found.invoice_kind,
            cause=found.cause,
            offered=found.offered,
        )


class LedgerPublicPayeeClassificationProjection(BaseModel):
    """The classification and category a public payee named on a waiting movement offers it.

    ``payee`` is the registry token of the public payee the counterparty names;
    the offer is applied only by the person, through the classify command.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    payee: str
    offered: BusinessClassification
    category_id: str


class LedgerTransactionReviewProjection(BaseModel):
    """A reviewed transaction with the group used by canonical list ordering.

    The own account is the register id the row is bound to, never its account
    number, so a listing can show and group by account without a second read.
    The reason's source says whether ``transaction.classification_reason`` is
    the person's own words; for a machine source the reason is a command's name
    and the served word, in the language named, stands for it.

    ``withholding`` is empty for a movement that pays no invoice stating a
    retención: its retención is absent, never zero.

    A row routed by a rental expense concept carries the concept's served words
    and their language; both are absent for every other row.

    ``takes_expense_category`` says whether the row reads a spending category:
    money out, or money in that refunds a documented purchase. Income alone is
    classified by its direction and offers no spending category.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction: LedgerTransactionProjection
    review_status: LedgerReviewStatus
    takes_expense_category: bool
    group_label: str | None
    own_account_id: OwnAccountId | None
    classification_reason_source: LedgerReasonSource
    classification_reason_words: str
    classification_reason_words_language: OutputLanguage | None
    withholding: tuple[LedgerMovementWithholdingProjection, ...] = ()
    gasto_capital_inmobiliario_words: str | None = None
    gasto_capital_inmobiliario_words_language: OutputLanguage | None = None
    #: Why a row that states no IVA category is outside IVA by its spending
    #: category, in ``iva_scope_words_language``; ``None`` for every other row.
    iva_scope_words: str | None = None
    iva_scope_words_language: OutputLanguage | None = None
    #: What a public payee the counterparty names offers a movement still
    #: waiting for its classification with no category; ``None`` otherwise.
    public_payee_classification: LedgerPublicPayeeClassificationProjection | None = None
    #: What the linked invoice says about classifying a movement still waiting
    #: for its classification; ``None`` for a classified or unlinked movement.
    linked_invoice_classification: LedgerLinkedInvoiceClassificationProjection | None = None
