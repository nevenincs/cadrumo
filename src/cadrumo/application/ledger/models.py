"""Strict Pydantic contracts for manual ledger transaction workflows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    NonNegativeInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from ...core.concepto_capital_mobiliario import ConceptoCapitalMobiliario
from ...core.decimal.grammar import is_non_negative_canonical_decimal
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import (
    DEFAULT_CURRENCY,
    DEFAULT_OUTPUT_LANGUAGE,
    OutputLanguage,
)
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.gasto_capital_inmobiliario import GastoCapitalInmobiliario
from ...core.hex import Hex64Str
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.identity.transaction_ids import TransactionId, TransactionIdReference
from ...core.iva_deduction_fact import IvaDeductionFactKind
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.codes import (
    IsoCurrencyCode,
    IsoCurrencyCodeText,
    normalise_iso_3166_alpha2_jurisdiction,
    normalise_iso_4217_currency,
)
from ...core.parsing.dates import parse_iso8601_date
from ...core.period import Period
from ...core.prorrata_exclusions import Art104TresExclusion
from ...core.text_bounds import NonEmptyStr
from ...domain.buckets.event import BUCKET_ACTOR_LABEL_MAX_LENGTH
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.iva_deduction_catalogue import require_iva_deduction_fact_kind
from ...domain.calculations.registry.prorrata_exclusions import require_art104_tres_exclusion
from ...domain.calculations.registry.prorrata_vocabulary import require_input_classification
from ...domain.iva.prorrata import InputClassification
from ...domain.iva.schema import EUMemberState, IvaCategory, IvaExemptionArticle
from ...domain.iva.vehicle_use import IvaVehicleUse
from ...domain.transactions.enums import TRANSFER_ALLOWED_STATES, BusinessClassification, TransactionDirection
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.eur_tax_substrate import EurTaxSubstrate
from ...domain.transactions.lineage_models import (
    TransactionEditLineageEntry,
    TransactionEvidenceProvenanceEntry,
    TransactionLifecycleLineageEntry,
)
from ...domain.transactions.m210_income_classification import M210IncomeClassification
from ...domain.transactions.model_validation import (
    refusable_figures_of,
    validate_business_pct_coupling,
    validate_figures_without_business,
    validate_iva_rate_is_fraction,
)
from ...domain.transactions.models import (
    BucketTransactionRef,
    Transaction,
)
from ...domain.transactions.own_accounts import OwnAccountId
from ...domain.transactions.rental_link import validate_rental_link_category
from ...domain.transactions.repository import ImportSummary
from ...domain.transactions.savings_link import validate_savings_link_category
from ..export.tabular import ExportSerializationFormat, verify_export_metadata
from ..review.filter import LedgerReviewStatus


def validate_iso_3166_jurisdiction(value: str | None) -> str | None:
    """Validate and normalise an ISO 3166-1 alpha-2 field value.

    Shared by ``source_jurisdiction`` and ``counterparty_country``, which are
    different FACTS -- where income arises, and where the counterparty is
    established -- that happen to share one shape. They are validated together
    only so a single model cannot accept two spellings of a country code; no
    call site may read either as the other.

    Accepts ``None`` (no jurisdiction declared) or a two-letter
    ISO 3166-1 alpha-2 uppercase country code such as ``"ES"`` or ``"DE"``.
    Strips surrounding whitespace before the check; raises :class:`ValueError`
    if the result is not exactly two ASCII alphabetic uppercase characters.

    Used by :class:`ManualLedgerTransactionCommand`,
    :class:`ManualLedgerTransactionPatch`, :class:`LedgerTransactionPayload`,
    and :class:`LedgerTransactionReviewPayload` as a shared ``@field_validator``
    body, replacing four identical inline copies.

    The shape policy itself is owned by
    :func:`~core.parsing.codes.normalise_iso_3166_alpha2_jurisdiction`, shared with
    :meth:`domain.transactions.models.Transaction.validate_source_jurisdiction`, so
    the application and domain boundaries cannot drift apart on which
    jurisdiction tokens they accept. This wrapper exists only to keep the
    application-layer :class:`ValueError` boundary.
    """
    return normalise_iso_3166_alpha2_jurisdiction(value)


@pydantic_validation_boundary
def _normalise_optional_ledger_text(value: str | None) -> str | None:
    """Strip an optional ledger input, collapsing blanks to an absent value."""
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed or None


_LedgerOptionalText = Annotated[str | None, AfterValidator(_normalise_optional_ledger_text)]

#: Longest a manual transaction's group label may be, stated once.
_GROUP_LABEL_MAX_LENGTH = 64

_LedgerOptionalGroupLabel = Annotated[
    Annotated[str, StringConstraints(max_length=_GROUP_LABEL_MAX_LENGTH)] | None,
    AfterValidator(_normalise_optional_ledger_text),
]
"""An optional group label, carrying the bound its create counterpart carries.

The patch model used the plain optional-text alias, which normalises but sets no
length, while the create command bounded the same field at sixty-four. So a
label too long to CREATE could be applied by EDITING, and nothing on the patch
path said otherwise. The two now read the same constant.

The bound sits on the ``str`` arm rather than on the union: a length constraint
applied to ``str | None`` is asked to measure ``None`` and raises at validation
time, which is not a subtle failure but is a confusing one -- it surfaces as a
TypeError from eleven unrelated tests rather than as a message about this field.
"""


class _LedgerCountryCodeModel(BaseModel):
    """Canonical ISO-country normalization for ledger command and read models."""

    model_config = STRICT_FROZEN_CONFIG

    @field_validator("source_jurisdiction", "counterparty_country", check_fields=False)
    @classmethod
    @pydantic_validation_boundary
    def _normalise_country_codes(cls, value: str | None) -> str | None:
        return validate_iso_3166_jurisdiction(value)


class ManualLedgerTransactionInput(_LedgerCountryCodeModel):
    """Canonical input normalization shared by manual-ledger create and patch DTOs."""

    @field_validator("currency", mode="before", check_fields=False)
    @classmethod
    @pydantic_validation_boundary
    def _normalise_currency(cls, value: object) -> object:
        if value is None:
            return None
        return normalise_iso_4217_currency(value)

    @field_validator("attachment_ids", check_fields=False)
    @classmethod
    @pydantic_validation_boundary
    def _normalise_identifier_tuple(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        normalised = tuple(item.strip() for item in value if item.strip())
        if len(set(normalised)) != len(normalised):
            raise ValueError("identifier tuple must not contain duplicates")
        return normalised

    @field_validator("art_104_tres_exclusion", mode="before", check_fields=False)
    @classmethod
    @pydantic_validation_boundary
    def _require_registry_art104_tres_exclusion(cls, value: object) -> object:
        """Structurally parse exclusion tokens without reading ambient authority."""
        if value is None or isinstance(value, Art104TresExclusion):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("Art104TresExclusion token must be a non-empty string")
            return Art104TresExclusion(stripped)
        return value

    @field_validator("deduction_fact_kind", mode="before", check_fields=False)
    @classmethod
    @pydantic_validation_boundary
    def _require_registry_deduction_fact_kind(cls, value: object) -> object:
        """Structurally parse deduction-kind tokens without reading ambient authority."""
        if value is None or isinstance(value, IvaDeductionFactKind):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("IvaDeductionFactKind token must be a non-empty string")
            return IvaDeductionFactKind.from_registry(stripped)
        return value

    @field_validator("input_classification", mode="before", check_fields=False)
    @classmethod
    @pydantic_validation_boundary
    def _require_registry_input_classification(cls, value: object) -> object:
        """Structurally parse input-use tokens without reading ambient authority."""
        if value is None or isinstance(value, InputClassification):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("InputClassification token must be a non-empty string")
            return InputClassification.from_registry(stripped)
        return value

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate governed IVA exclusion, deduction kind, and input classification against ``authority``."""
        selected = require_explicit_authority(authority, subject=type(self).__name__)
        exclusion = getattr(self, "art_104_tres_exclusion", None)
        if exclusion is not None:
            require_art104_tres_exclusion(exclusion, authority=selected)
        deduction = getattr(self, "deduction_fact_kind", None)
        if deduction is not None:
            require_iva_deduction_fact_kind(deduction, authority=selected)
        classification = getattr(self, "input_classification", None)
        if classification is not None:
            require_input_classification(classification, authority=selected)
        return self


class ManualLedgerTransactionCommand(ManualLedgerTransactionInput):
    """Backend command for creating or updating one manual ledger transaction."""

    bucket_id: BucketId
    booked_date: date
    value_date: date | None = None
    #: The LIVA art. 75 devengo date of what this row settles, as the operator
    #: states it. Absent means the IVA placement falls back to the bank movement
    #: date and says so. Never derived from a bank date.
    operation_date: date | None = None
    #: The LIRPF art. 14 / RIRPF art. 7 date on which this row's income or
    #: expense accrues for Renta, as the operator states it. Never derived from
    #: a bank date, an invoice or ``operation_date``. Distinct from
    #: ``operation_date`` (the LIVA art. 75 IVA devengo) because the two can
    #: differ: an advance moves IVA at payment while the income accrues on
    #: delivery. It moves no IVA period.
    accrual_date: date | None = None
    amount: Decimal
    currency: IsoCurrencyCode = DEFAULT_CURRENCY
    direction: TransactionDirection
    counterparty: _LedgerOptionalText = None
    #: Empty when the movement carries no text; never a placeholder.
    description: str
    business_classification: BusinessClassification = BusinessClassification.NOT_YET_PROCESSED
    business_pct: Decimal | None = None
    category_id: _LedgerOptionalText = None
    taxable_base: Decimal | None = None
    iva_rate: Decimal | None = None
    iva_amount: Decimal | None = None
    recargo_amount: Decimal | None = None
    #: The euro base and cuota a foreign-currency row declares for IVA, and every
    #: pair the row has carried (LIVA art. 79.Once). Built by the write path from
    #: what the person states or asks to derive; never inferred.
    eur_tax_substrate: EurTaxSubstrate | None = None
    eur_tax_substrate_history: tuple[EurTaxSubstrate, ...] = ()
    irpf_category: _LedgerOptionalText = None
    m210_income_classification: M210IncomeClassification | None = None
    usage_ratio_id: _LedgerOptionalText = None
    prorrata_reference: _LedgerOptionalText = None
    purchase_invoice_evidence_id: _LedgerOptionalText = None
    attachment_ids: tuple[str, ...] = ()
    notes: str = ""
    iva_category: IvaCategory | None = None
    #: The Ley 37/1992 art. 20.Uno exemption a DOMESTIC_EXEMPT row falls under, as
    #: the operator states it. Whether the operation gives the right to deduct
    #: depends on it, so it is never inferred from the category or the counterparty.
    exemption_article: IvaExemptionArticle | None = None
    #: Operator-declared M303 deduction source. The taxonomy is documented as
    #: non-inferable, so it is carried from the operator rather than derived
    #: from the category, the direction, or the counterparty country.
    deduction_fact_kind: IvaDeductionFactKind | None = None
    #: The bienes-inversion register identity a LIVA art. 108 acquisition deducts
    #: against. Required by fact 0085 for every investment deduction kind and
    #: forbidden on every other one, and checked for reciprocity against the
    #: register record's own ``acquisition_ledger_id``. Carried from the operator
    #: because the register record is declared separately, after the ledger row
    #: exists, and nothing in the movement itself identifies the asset.
    investment_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    #: What the row's vehicle is, where LIVA art. 95.Tres.2.ª treats it apart from the
    #: general presumption. Read only for a category under that presumption.
    iva_vehicle_use: IvaVehicleUse | None = None
    #: The earlier ejercicio whose charge the row regularises (a RETA cuota, TRLGSS art. 308).
    regularized_year: FourDigitYear | None = None
    counterparty_country: str | None = None
    counterparty_identification_state: EUMemberState | None = None
    #: The stored lease an income row of a let property belongs to, by row key.
    arrendamiento_ref: _LedgerOptionalText = None
    #: The stored property an expense row belongs to, by row key.
    inmueble_ref: _LedgerOptionalText = None
    #: Which kind of property expense the row is; the registry names the casilla it feeds.
    gasto_capital_inmobiliario: GastoCapitalInmobiliario | None = None
    #: The stored savings position an income or expense row belongs to, by row key.
    posicion_ref: _LedgerOptionalText = None
    #: What the row is within its position; the registry names the Modelo 100 record it feeds.
    concepto_capital_mobiliario: ConceptoCapitalMobiliario | None = None
    art_104_tres_exclusion: Art104TresExclusion | None = None
    input_classification: InputClassification | None = None
    prorrata_sector_id: str | None = Field(default=None, min_length=1, max_length=64)
    actor: str = Field(default="operator", min_length=1)
    source_command: str = Field(default="aeat app ledger add", min_length=1)
    idempotency_key: _LedgerOptionalText = None
    classified_by_override: _LedgerOptionalText = None
    source_jurisdiction: str | None = None
    group_label: str | None = Field(default=None, max_length=_GROUP_LABEL_MAX_LENGTH)
    own_account_id: OwnAccountId | None = None

    @field_validator(
        "bucket_id",
        "actor",
        "source_command",
    )
    @classmethod
    @pydantic_validation_boundary
    def _trim_required_text(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("field must not be blank")
        return trimmed

    @field_validator("description")
    @classmethod
    @pydantic_validation_boundary
    def _trim_description(cls, value: str) -> str:
        return value.strip()

    @field_validator("notes")
    @classmethod
    @pydantic_validation_boundary
    def _trim_notes(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_business_percentage(self) -> Self:
        """Ask the domain whether this classification and share agree."""
        validate_business_pct_coupling(self.business_classification, self.business_pct)
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_figures_without_business(self) -> Self:
        """Ask the domain whether this classification takes the business figures the command writes."""
        validate_figures_without_business(
            self.business_classification, refusable_figures_of(self.business_classification, self)
        )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_rental_link_category(self) -> Self:
        """Ask the domain whether a linked row carries the rental income category."""
        validate_rental_link_category(
            arrendamiento_ref=self.arrendamiento_ref,
            inmueble_ref=self.inmueble_ref,
            classification=self.business_classification,
            irpf_category=self.irpf_category,
        )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_savings_link_category(self) -> Self:
        """Ask the domain whether a linked row carries the capital-mobiliario income category."""
        validate_savings_link_category(
            posicion_ref=self.posicion_ref,
            classification=self.business_classification,
            irpf_category=self.irpf_category,
        )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_direction_policy(self) -> Self:
        if self.amount < Decimal("0"):
            raise TransactionValidationError(
                "manual ledger transaction amount must be a non-negative magnitude; "
                "set the flow with --direction (OUTGOING / INCOMING / INTERNAL_TRANSFER), not a negative amount",
            )
        if self.amount == Decimal("0"):
            raise TransactionValidationError(
                "manual ledger transaction amount must be non-zero; attach zero-value evidence to an existing row",
            )
        if self.direction is TransactionDirection.INTERNAL_TRANSFER:
            self._validate_internal_transfer_payload()
        return self

    def _validate_internal_transfer_payload(self) -> None:
        if self.business_classification not in TRANSFER_ALLOWED_STATES:
            raise TransactionValidationError(
                "INTERNAL_TRANSFER rows must not be classified as tax-relevant business rows",
            )
        forbidden = {
            "category_id": self.category_id,
            "operation_date": self.operation_date,
            "accrual_date": self.accrual_date,
            "iva_category": self.iva_category,
            "exemption_article": self.exemption_article,
            "deduction_fact_kind": self.deduction_fact_kind,
            "investment_asset_id": self.investment_asset_id,
            "iva_vehicle_use": self.iva_vehicle_use,
            "regularized_year": self.regularized_year,
            "arrendamiento_ref": self.arrendamiento_ref,
            "inmueble_ref": self.inmueble_ref,
            "gasto_capital_inmobiliario": self.gasto_capital_inmobiliario,
            "posicion_ref": self.posicion_ref,
            "concepto_capital_mobiliario": self.concepto_capital_mobiliario,
            "taxable_base": self.taxable_base,
            "iva_rate": self.iva_rate,
            "iva_amount": self.iva_amount,
            "recargo_amount": self.recargo_amount,
            "irpf_category": self.irpf_category,
            "m210_income_classification": self.m210_income_classification,
            "usage_ratio_id": self.usage_ratio_id,
            "prorrata_reference": self.prorrata_reference,
            "art_104_tres_exclusion": self.art_104_tres_exclusion,
            "input_classification": self.input_classification,
            "prorrata_sector_id": self.prorrata_sector_id,
            "purchase_invoice_evidence_id": self.purchase_invoice_evidence_id,
            "attachment_ids": self.attachment_ids,
        }
        populated = tuple(key for key, value in forbidden.items() if value not in (None, ()))
        if populated:
            joined = ", ".join(populated)
            raise TransactionValidationError(f"INTERNAL_TRANSFER rows must not carry tax or evidence fields: {joined}")


class ManualLedgerTransactionPatch(ManualLedgerTransactionInput):
    """Typed partial update for one bucket-scoped ledger transaction."""

    booked_date: date | None = None
    value_date: date | None = None
    operation_date: date | None = None
    accrual_date: date | None = None
    amount: Decimal | None = None
    # The create command validates this and the patch did not, so an operator
    # could not CREATE a row with a malformed currency but could EDIT one into
    # having it. Same operator, same field, two answers.
    currency: IsoCurrencyCode | None = None
    direction: TransactionDirection | None = None
    counterparty: _LedgerOptionalText = None
    description: _LedgerOptionalText = None
    business_classification: BusinessClassification | None = None
    business_pct: Decimal | None = None
    category_id: _LedgerOptionalText = None
    taxable_base: Decimal | None = None
    iva_rate: Decimal | None = None
    iva_amount: Decimal | None = None
    recargo_amount: Decimal | None = None
    #: The euro base and cuota the person states for a foreign-currency row; one
    #: left out keeps the figure the row holds, and all cleared withdraws the
    #: figures. A row carrying a recargo de equivalencia states its euro recargo
    #: with them.
    taxable_base_eur: Decimal | None = None
    iva_amount_eur: Decimal | None = None
    recargo_amount_eur: Decimal | None = None
    #: Work the euro base and cuota out from the row's stored rate at the devengo
    #: (LIVA art. 79.Once) instead of stating them.
    derive_eur_figures: bool = False
    irpf_category: _LedgerOptionalText = None
    m210_income_classification: M210IncomeClassification | None = None
    usage_ratio_id: _LedgerOptionalText = None
    prorrata_reference: _LedgerOptionalText = None
    purchase_invoice_evidence_id: _LedgerOptionalText = None
    attachment_ids: tuple[str, ...] | None = None
    notes: _LedgerOptionalText = None
    iva_category: IvaCategory | None = None
    exemption_article: IvaExemptionArticle | None = None
    deduction_fact_kind: IvaDeductionFactKind | None = None
    investment_asset_id: str | None = Field(default=None, min_length=1, max_length=128)
    #: What the row's vehicle is, where LIVA art. 95.Tres.2.ª treats it apart from the
    #: general presumption. Read only for a category under that presumption.
    iva_vehicle_use: IvaVehicleUse | None = None
    #: The earlier ejercicio whose charge the row regularises (a RETA cuota, TRLGSS art. 308).
    regularized_year: FourDigitYear | None = None
    counterparty_country: str | None = None
    counterparty_identification_state: EUMemberState | None = None
    arrendamiento_ref: _LedgerOptionalText = None
    inmueble_ref: _LedgerOptionalText = None
    gasto_capital_inmobiliario: GastoCapitalInmobiliario | None = None
    posicion_ref: _LedgerOptionalText = None
    concepto_capital_mobiliario: ConceptoCapitalMobiliario | None = None
    source_jurisdiction: str | None = None
    group_label: _LedgerOptionalGroupLabel = None
    own_account_id: OwnAccountId | None = None

    @field_validator("iva_rate")
    @classmethod
    @pydantic_validation_boundary
    def _iva_rate_is_a_fraction(cls, value: Decimal | None) -> Decimal | None:
        return validate_iva_rate_is_fraction(value)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_change(self) -> Self:
        if not self.model_fields_set:
            raise TransactionValidationError("manual ledger patch must carry at least one field")
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _euro_figures_are_one_answer(self) -> Self:
        """Either state the euro figures or derive them, not both."""
        stated = {"taxable_base_eur", "iva_amount_eur", "recargo_amount_eur"} & self.model_fields_set
        if stated and self.derive_eur_figures:
            raise TransactionValidationError("euro figures are either stated or derived from the stored rate, not both")
        return self


class ManualLedgerTransactionResult(BaseModel):
    """Backend result for a persisted manual ledger transaction mutation.

    ``stale_finalized_revisions`` is populated only by an evidence-only
    attachment that landed on a row a finalized revision cites. Those revisions
    bundled their ledger evidence BEFORE the attachment, so their frozen bundles
    no longer show the proof the row now carries: the operator must recalculate
    for the evidence to reach a draft. The field is structured provenance for the
    caller to project into an operator notice, never a refusal.
    """

    model_config = STRICT_FROZEN_CONFIG

    ref: BucketTransactionRef
    transaction: Transaction
    bucket_event_ids: tuple[str, ...] = ()
    stale_finalized_revisions: tuple[LedgerRemovalBlocker, ...] = ()


IsoDateText = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
"""A calendar date as the wire carries it, ``YYYY-MM-DD``, fixed at ten characters."""

DiagnosticKind = Annotated[str, StringConstraints(min_length=1, max_length=32)]
"""What an import diagnostic is about."""

DiagnosticSeverity = Annotated[str, StringConstraints(min_length=1, max_length=16)]
"""How loudly an import diagnostic asks to be read."""

DiagnosticMessage = Annotated[str, StringConstraints(min_length=1, max_length=128)]
"""The operator-facing sentence an import diagnostic carries."""


class LedgerTransactionPayload(_LedgerCountryCodeModel):
    """Canonical read projection for one ledger transaction."""

    transaction_id: TransactionId
    date: IsoDateText
    booked_date: IsoDateText
    value_date: str | None = None
    operation_date: str | None = None
    accrual_date: str | None = None
    amount: str = Field(min_length=1)
    currency: IsoCurrencyCode
    direction: str = Field(min_length=1)
    counterparty: str = ""
    description: str
    # The reference the bank statement printed for the movement; None when it printed none.
    statement_reference: str | None = None
    business_classification: str = Field(min_length=1)
    business_pct: str | None = None
    category_id: str | None = None
    taxable_base: str | None = None
    iva_rate: str | None = None
    iva_amount: str | None = None
    recargo_amount: str | None = None
    iva_category: str | None = None
    deduction_fact_kind: str | None = None
    investment_asset_id: str | None = None
    # The earlier ejercicio a regularisation payment or refund settles, in four digits.
    regularized_year: str | None = None
    counterparty_country: str | None = None
    counterparty_identification_state: str | None = None
    irpf_category: str | None = None
    m210_income_classification: M210IncomeClassification | None = None
    usage_ratio_id: str | None = None
    prorrata_reference: str | None = None
    # The rental links the row stores: the stable key of the lease an income row belongs to, or of the
    # property an expense row belongs to with the expense concept token it is routed by. Never row indexes.
    arrendamiento_ref: str | None = None
    inmueble_ref: str | None = None
    gasto_capital_inmobiliario: str | None = None
    purchase_invoice_evidence_id: str | None = None
    invoice_id: str | None = None
    attachment_ids: tuple[str, ...] = ()
    notes: str = ""
    lifecycle_state: str = Field(min_length=1)
    classified_by: str = Field(min_length=1)
    # Whose decision the classification is, as opposed to ``classified_by``, the last write's stamp: a
    # derivation of the IVA figures restamps the row without deciding anything.
    classification_decided_by: str = Field(min_length=1)
    # True when Cadrumo's derivation last wrote the row's base, rate and IVA.
    figures_derived: bool
    # Decision-provenance fields: the "why" behind the active
    # classification decision, surfaced alongside `classified_by` so an
    # operator can answer "why was this classified as X" from one read.
    classified_at: str | None = None
    classification_reason: str = ""
    classification_confidence: str | None = None
    source_jurisdiction: str | None = None
    # FX provenance for foreign-currency rows: the
    # EUR-equivalent and the applied CCY->EUR rate, so list/review/export surface
    # the converted value rather than only the native amount. None for EUR rows.
    value_in_eur: str | None = None
    fx_rate: str | None = None
    # The euro base and cuota a foreign-currency row declares for IVA (LIVA art.
    # 79.Once), how they came to be, and the conversion a derived pair names.
    taxable_base_eur: str | None = None
    iva_amount_eur: str | None = None
    recargo_amount_eur: str | None = None
    eur_figures_origin: str | None = None
    eur_figures_rate: str | None = None
    eur_figures_rate_date: str | None = None
    eur_figures_rate_source: str | None = None
    # Persistence-record lifecycle timestamps (ledger-interface-contract D6),
    # rendered as ISO-8601 strings.
    created_at: str
    modified_at: str


class LedgerTransactionReviewPayload(LedgerTransactionPayload):
    """Canonical read projection for one ledger transaction plus review status.

    Extends :class:`LedgerTransactionPayload` with the derived operator
    ``review_status`` so the two projections share one field set, validator, and
    config; ``review_status`` serialises after the inherited fields.
    """

    review_status: LedgerReviewStatus


class LedgerTransactionResultPayload(BaseModel):
    """Canonical projection for a single ledger mutation/read result."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    transaction_id: TransactionId
    review_status: LedgerReviewStatus
    transaction: LedgerTransactionPayload


class LedgerTransactionTrackingPayload(BaseModel):
    """Durable event lineage fields for one ledger transaction."""

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: TransactionId
    # Imported transactions carry no creation bucket-event id (it is set only
    # for rows created via `ledger add`); `ledger track` must render lineage for
    # imported rows too, so this field is nullable rather than required.
    created_event_id: str | None = Field(default=None, min_length=1)
    evidence_provenance: tuple[TransactionEvidenceProvenanceEntry, ...]
    edit_lineage: tuple[TransactionEditLineageEntry, ...]
    lifecycle_state: str = Field(min_length=1)
    lifecycle_lineage: tuple[TransactionLifecycleLineageEntry, ...]


class SplitChildCommand(BaseModel):
    """One slice of an N-way split.

    Attributes:
        amount: Non-negative magnitude Decimal in the parent's currency;
            direction is inherited from the parent (the split builder copies
            ``parent.direction`` onto every child).
        description: Non-blank narrative for this slice.
        counterparty: Optional override; falls back to the parent's
            counterparty when ``None``.
        booked_date: Optional override; falls back to the parent's
            ``booked_date``.
        value_date: Optional override; falls back to the parent's
            ``value_date``.
    """

    model_config = STRICT_FROZEN_CONFIG

    amount: Decimal
    description: str = Field(min_length=1, max_length=1024)
    counterparty: str | None = None
    booked_date: date | None = None
    value_date: date | None = None

    @field_validator("description")
    @classmethod
    @pydantic_validation_boundary
    def _trim_description(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("description must not be blank")
        return trimmed

    @field_validator("counterparty")
    @classmethod
    @pydantic_validation_boundary
    def _trim_counterparty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None


class SplitTransactionResult(BaseModel):
    """Backend result of a successful N-way split."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    parent_transaction_id: TransactionId
    split_group_id: Hex64Str
    child_transaction_ids: tuple[str, ...]
    parent_transaction: Transaction
    child_transactions: tuple[Transaction, ...]
    bucket_event_id: Hex64Str


class MergeTransactionsResult(BaseModel):
    """Backend result of a successful split re-merge."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    split_group_id: Hex64Str
    parent_transaction_id: TransactionId
    merged_transaction_id: TransactionId
    source_child_ids: tuple[str, ...]
    merged_transaction: Transaction
    parent_transaction: Transaction
    bucket_event_id: Hex64Str


class LedgerImportOperationResult(BaseModel):
    """Backend result for an imported ledger transaction batch."""

    model_config = STRICT_FROZEN_CONFIG

    summary: ImportSummary
    import_batch_id: Hex64Str | None = None
    bucket_event_ids: tuple[str, ...] = ()


class LedgerSourceValidationReport(BaseModel):
    """Backend read model for source-provider validation details."""

    model_config = STRICT_FROZEN_CONFIG

    valid: bool
    warnings: tuple[str, ...] = ()
    encoding: str | None = None
    dialect: str | None = None


class LedgerSourceVerificationReport(BaseModel):
    """Backend read model for optional source-file verification."""

    model_config = STRICT_FROZEN_CONFIG

    requested: bool
    path: str | None = None
    sha256: str | None = None


class LedgerImportDiagnosticReport(BaseModel):
    """Backend read model for one persisted or dry-run import diagnostic."""

    model_config = STRICT_FROZEN_CONFIG

    kind: DiagnosticKind
    severity: DiagnosticSeverity
    message: DiagnosticMessage
    source_path: str | None = None
    source_locator: str | None = None
    affected_transaction_ids: tuple[str, ...] = ()


class LedgerSourceImportCommand(BaseModel):
    """Backend command for importing ledger rows from an operator source file."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId | None = Field(default=None)
    path: Path
    provider: str = Field(min_length=1)
    dry_run: bool = False
    verify: bool = False
    source: Path | None = None
    period: Period | None = None
    own_account_id: OwnAccountId | None = None
    actor: str = Field(default="operator", min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    source_command: str = Field(default="aeat app ledger import", min_length=1, max_length=128)

    @field_validator("bucket_id", "provider", "actor", "source_command")
    @classmethod
    @pydantic_validation_boundary
    def _trim_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise TransactionValidationError("ledger source import command text fields must not be blank")
        return trimmed


type LedgerImportPreviewOutcome = Literal["new", "already_in_ledger", "likely_duplicate"]
"""What an import does with one parsed row: writes it, skips it as stored, or writes it flagged."""


class LedgerImportPreviewRow(BaseModel):
    """One parsed statement row as a dry run read it, before anything is written.

    The fields are the parsed values the import would store: dates and the
    amount as canonical text, the amount a magnitude whose flow is
    ``direction``. ``counterparty`` is the one the source's own column states;
    none is read out of the concept.
    """

    model_config = STRICT_FROZEN_CONFIG

    booked_date: date
    value_date: date | None = None
    amount: str
    currency: IsoCurrencyCodeText
    direction: TransactionDirection
    description: str
    counterparty: str | None = None
    outcome: LedgerImportPreviewOutcome

    @field_validator("amount")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_magnitude(cls, value: str) -> str:
        if not is_non_negative_canonical_decimal(value):
            raise TransactionValidationError("a previewed amount is a canonical non-negative decimal")
        return value


class LedgerSourceImportResult(BaseModel):
    """Backend result for source-file import diagnostics and persistence."""

    model_config = STRICT_FROZEN_CONFIG

    rows: NonNegativeInt
    imported: NonNegativeInt
    skipped: NonNegativeInt
    likely_duplicates: int = Field(default=0, ge=0)
    dry_run: bool
    verify: bool
    period: Period | None = None
    bucket_id: BucketId | None = None
    import_batch_id: str | None = None
    bucket_event_ids: tuple[str, ...] = ()
    imported_transaction_refs: tuple[BucketTransactionRef, ...] = ()
    skipped_transaction_refs: tuple[BucketTransactionRef, ...] = ()
    likely_duplicate_transaction_refs: tuple[BucketTransactionRef, ...] = ()
    # Tuples because a DIRECTORY import produces one of each per file. They were
    # single, so the fold that combines per-file results could keep only the
    # first and the other files' findings were unreachable -- a directory import
    # reported one file's validation as though it were the import's.
    #
    # A single-file import carries a one-tuple. That is the shape the fold
    # concatenates, and it means the single and the many are the same type
    # rather than two spellings a caller has to tell apart.
    validations: tuple[LedgerSourceValidationReport, ...]
    sources: tuple[LedgerSourceVerificationReport, ...]
    diagnostics: tuple[LedgerImportDiagnosticReport, ...] = ()
    preview_rows: tuple[LedgerImportPreviewRow, ...] = ()
    """A dry run's parsed rows in source order with what the import does with each; empty for a write."""


class LedgerReviewQuery(BaseModel):
    """Backend query for operator review rows in one bucket ledger."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    period: Period | None = None
    status: str | None = None
    issue: str | None = None
    import_id: str | None = None
    classification: str | None = None
    text: str | None = None
    direction: str | None = None
    own_account_id: OwnAccountId | None = None
    transaction_id: TransactionId | None = None

    @field_validator(
        "bucket_id",
        "status",
        "issue",
        "import_id",
        "classification",
        "text",
        "direction",
        "transaction_id",
    )
    @classmethod
    @pydantic_validation_boundary
    def _trim_optional_query_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise TransactionValidationError("ledger review query text fields must not be blank")
        return trimmed


class LedgerReviewRow(BaseModel):
    """Backend projection for one ledger review row.

    ``id`` is the content-addressed ledger transaction identity, not merely a
    64-character string: it is the value the operator passes back to address
    the row, so an id that is the right length but not a digest names nothing.
    """

    model_config = STRICT_FROZEN_CONFIG

    id: TransactionId
    date: IsoDateText
    amount: str = Field(min_length=1)
    description: str
    status: str = Field(min_length=1)
    transaction: LedgerTransactionPayload | None = None


class LedgerReviewQueryResult(BaseModel):
    """Backend result for operator ledger review queries."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    rows: tuple[LedgerReviewRow, ...]
    filters: tuple[str, ...] = ()


class LedgerStatusReport(BaseModel):
    """Backend read model summarizing one bucket's ledger transaction state."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    # Money roll-up over active business/mixed rows (period-scoped when --period
    # is given): the readiness/year-end money picture (gross EUR, not a registry
    # calculation).
    business_income_total: str = "0.00"
    business_expense_total: str = "0.00"
    business_net_total: str = "0.00"
    total_count: NonNegativeInt
    active_count: NonNegativeInt
    archived_count: NonNegativeInt
    stashed_count: NonNegativeInt
    split_count: int = Field(ge=0, default=0)
    pending_review_count: NonNegativeInt
    reviewed_count: NonNegativeInt
    skipped_count: NonNegativeInt
    period: Period | None = None
    checked_transaction_count: int = Field(default=0, ge=0)
    readiness_issue_count: int = Field(default=0, ge=0)
    # Active business rows left OUT of the money roll-up because they are
    # foreign-currency with no conversion applied. They have no EUR value to
    # add, so the totals above are a total of everything else; a non-zero count
    # says the picture is partial and which way to close it (convert the rows),
    # rather than letting a foreign figure sit in a euro total at face value.
    unconverted_currency_count: int = Field(default=0, ge=0)
    ready: bool | None = None


class LedgerRemovalBlocker(BaseModel):
    """Finalized modelo revision that prevents ledger transaction removal."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    revision_state: str = Field(min_length=1)
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: str = Field(min_length=1, max_length=16)


class LedgerTransactionRemovalReport(BaseModel):
    """Backend report for one bucket-local ledger transaction removal."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    transaction_id: TransactionId
    removed: bool = False
    dry_run: bool = False
    actor: str = Field(min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    reason: str = ""
    cascaded_purchase_invoice_evidence_ids: tuple[str, ...] = ()
    cascaded_attachment_ids: tuple[str, ...] = ()
    blocking_modelo_references: tuple[LedgerRemovalBlocker, ...] = ()
    # DRAFT (BORRADOR) revisions that still cite the removed row. Removal
    # proceeds, but each named draft will assert an income/expense no longer in
    # the books until recalculated; surfaced as a non-blocking advisory, kept
    # distinct from ``blocking_modelo_references`` (no-silent-under-declaration).
    stale_draft_revision_references: tuple[LedgerRemovalBlocker, ...] = ()
    bucket_event_ids: tuple[str, ...] = ()


class LedgerCatalogueResetReport(BaseModel):
    """Backend report for a protected bucket-local ledger catalogue reset."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    removed_transaction_ids: tuple[str, ...] = ()
    reset: bool = False
    dry_run: bool = False
    actor: str = Field(min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    reason: str = ""
    cascaded_purchase_invoice_evidence_ids: tuple[str, ...] = ()
    cascaded_attachment_ids: tuple[str, ...] = ()
    blocking_modelo_references: tuple[LedgerRemovalBlocker, ...] = ()
    # DRAFT (BORRADOR) revisions that still cite a reset row. Reset proceeds, but
    # each named draft will assert an income/expense no longer in the books until
    # recalculated; surfaced as a non-blocking advisory, kept distinct from
    # ``blocking_modelo_references`` (no-silent-under-declaration).
    stale_draft_revision_references: tuple[LedgerRemovalBlocker, ...] = ()
    bucket_event_ids: tuple[str, ...] = ()


class LedgerExportCommand(BaseModel):
    """Backend command for exporting one bucket's ledger rows to a file a person reads.

    The file is written in ``language``: the ledger grid's columns, headings and
    words, figures and dates in that language's marks (a workbook keeps them as
    numbers and dates), the linked invoice by its number and the counterparty's
    NIF where an invoice states it, and no internal identifier.
    """

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    export_format: ExportSerializationFormat = ExportSerializationFormat.CSV
    include_inactive: bool = False
    output_path: Path | None = None
    # The period filter, carried as a typed :class:`Period` date span built
    # from the ``(--year, AEAT token)`` pair: the export takes the rows whose
    # effective date falls in the period and reads only those.
    period: Period | None = None
    # Asks for every period instead: the rows are read one filing year at a
    # time, so the whole ledger is exported only when this is asked for.
    every_period: bool = False
    actor: str = Field(default="operator", min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    source_command: str = Field(default="aeat app ledger export", min_length=1, max_length=128)
    language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE

    @field_validator("bucket_id", "actor", "source_command")
    @classmethod
    @pydantic_validation_boundary
    def _trim_required_text(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise TransactionValidationError("ledger export command text fields must not be blank")
        return trimmed

    @model_validator(mode="after")
    def _one_selection(self) -> Self:
        if self.every_period and self.period is not None:
            raise ValueError("a ledger export names one period or asks for every period, not both")
        return self


class BulkClassifyRow(BaseModel):
    """One row from a ``ledger classify --file`` CSV input file.

    Required columns: ``transaction_id``, ``classification``.
    Optional columns: ``category_id``, ``business_pct``, ``usage_ratio_id``,
    ``taxable_base``, ``iva_rate``, ``iva_amount``, ``iva_category``,
    ``irpf_category``, ``arrendamiento_ref``, ``inmueble_ref``,
    ``gasto_capital_inmobiliario``, ``posicion_ref``, ``concepto_capital_mobiliario``,
    ``notes``. Blank optional cells preserve existing values.
    Unknown column names are rejected pre-persistence to protect against
    silent field mis-mapping. The IVA facts (``taxable_base``, ``iva_rate``,
    ``iva_amount``) are typed ``Decimal`` exactly as the single-classify path
    coerces them, so a malformed value reds the row rather than coercing
    silently.
    """

    model_config = STRICT_FROZEN_CONFIG

    #: What the operator typed, not a resolved id. A CSV names rows the way a
    #: terminal does -- by the short display id ``ledger list`` prints -- and
    #: typing this as the resolved 64-character id refused every such row at
    #: parse time, before ``resolve_transaction_id`` in the apply path could
    #: resolve it. The single-row verb has always accepted a prefix.
    transaction_id: TransactionIdReference
    classification: BusinessClassification
    category_id: str | None = None
    notes: str | None = None
    business_pct: Decimal | None = None
    usage_ratio_id: str | None = None
    taxable_base: Decimal | None = None
    iva_rate: Decimal | None = None
    iva_amount: Decimal | None = None
    iva_category: IvaCategory | None = None
    irpf_category: str | None = None
    arrendamiento_ref: str | None = None
    inmueble_ref: str | None = None
    gasto_capital_inmobiliario: str | None = None
    posicion_ref: str | None = None
    concepto_capital_mobiliario: str | None = None


class BulkClassifyFailure(BaseModel):
    """One failed row from a ``ledger classify --file`` operation."""

    model_config = STRICT_FROZEN_CONFIG

    row_index: NonNegativeInt
    transaction_id: str
    reason: str = Field(min_length=1)


class BulkClassifyResult(BaseModel):
    """Aggregate result for a ``ledger classify --file`` operation.

    Uses partial-success semantics matching the ledger import pattern:
    all parseable rows that pass validation are applied; failures are
    collected into ``failures`` and reported without aborting the batch.
    """

    model_config = STRICT_FROZEN_CONFIG

    total: NonNegativeInt
    applied: NonNegativeInt
    skipped: NonNegativeInt
    failures: tuple[BulkClassifyFailure, ...] = ()
    bucket_event_ids: tuple[str, ...] = ()


BULK_CLASSIFY_ALLOWED_COLUMNS: frozenset[str] = frozenset(
    {
        "transaction_id",
        "classification",
        "category_id",
        "business_pct",
        "usage_ratio_id",
        "taxable_base",
        "iva_rate",
        "iva_amount",
        "iva_category",
        "irpf_category",
        "arrendamiento_ref",
        "inmueble_ref",
        "gasto_capital_inmobiliario",
        "posicion_ref",
        "concepto_capital_mobiliario",
        "notes",
    },
)


class ApplyRulesAppliedRow(BaseModel):
    """One successfully rule-applied transaction from ``ledger rule apply``."""

    model_config = STRICT_FROZEN_CONFIG

    transaction_id: TransactionId
    matched_rule_id: str = Field(min_length=1)
    classification: BusinessClassification


class ApplyRulesResult(BaseModel):
    """Aggregate result for a ``ledger rule apply`` operation."""

    model_config = STRICT_FROZEN_CONFIG

    rules_evaluated: NonNegativeInt
    transactions_scanned: NonNegativeInt
    matched: NonNegativeInt
    skipped_already_classified: NonNegativeInt
    no_match: NonNegativeInt
    applied: tuple[ApplyRulesAppliedRow, ...] = ()
    bucket_event_ids: tuple[str, ...] = ()


class LedgerExportRow(BaseModel):
    """One serialized ledger transaction row exported from the canonical catalogue."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    transaction_id: TransactionId
    lifecycle_state: NonEmptyStr
    invoice_id: str = ""
    booked_date: IsoDateText
    value_date: str = ""
    operation_date: str = ""
    accrual_date: str = ""
    effective_date: IsoDateText
    amount: NonEmptyStr
    currency: IsoCurrencyCode
    direction: NonEmptyStr
    counterparty: str = ""
    description: str
    business_classification: NonEmptyStr
    business_pct: str = ""
    category_id: str = ""
    taxable_base: str = ""
    iva_rate: str = ""
    iva_amount: str = ""
    iva_category: str = ""
    counterparty_country: str = ""
    counterparty_identification_state: str = ""
    irpf_category: str = ""
    usage_ratio_id: str = ""
    prorrata_reference: str = ""
    purchase_invoice_evidence_id: str = ""
    attachment_ids: str = ""
    notes: str = ""
    created_by: str = ""
    created_source_command: str = ""
    source_jurisdiction: str = ""
    # The own account's label, never its identity; "" for a row bound to no registered account.
    own_account_label: str = ""
    # FX provenance on the export hand-off: EUR
    # magnitude + applied CCY->EUR rate for foreign rows; "" for EUR-native rows.
    value_in_eur: str = ""
    fx_rate: str = ""

    @field_validator("booked_date", "effective_date")
    @classmethod
    @pydantic_validation_boundary
    def _require_iso_date(cls, value: str) -> str:
        """Keep a mandatory exported date parseable without changing its form.

        The row stores dates as the strings the serializer emits, so the type
        cannot carry this and the model has to ask. Declared HERE rather than on
        the CLI projection that used to hold it: this row is what
        ``export_ledger_snapshot`` writes, and a rule enforced only on the way
        out through JSON leaves the CSV and the persisted snapshot ungoverned.
        """
        if parse_iso8601_date(value) is None:
            raise ValueError("must be an ISO-8601 date")
        return value

    @field_validator("value_date", "operation_date", "accrual_date")
    @classmethod
    @pydantic_validation_boundary
    def _validate_optional_iso_date(cls, value: str) -> str:
        """The same rule where the serializer spells an absent column as ``""``."""
        if value:
            cls._require_iso_date(value)
        return value

    @field_validator("amount", "taxable_base", "iva_amount", "value_in_eur")
    @classmethod
    @pydantic_validation_boundary
    def _require_non_negative_decimal(cls, value: str) -> str:
        """Refuse an export amount the ledger could never have stored.

        The sign rule is the parser's own ``signed`` axis rather than a
        comparison written here: a ledger amount is a magnitude and direction
        lives on its own enum, so "non-negative" is a property of the grammar,
        not a threshold this row gets to pick.
        """
        if not value:
            return value
        if not is_non_negative_canonical_decimal(value):
            raise ValueError("must be a non-negative canonical decimal")
        return value


class LedgerExportResult(BaseModel):
    """Backend result for an exported canonical ledger transaction snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    export_id: Hex64Str
    export_format: ExportSerializationFormat
    media_type: str = Field(min_length=1)
    filename_extension: str = Field(min_length=1)
    row_count: NonNegativeInt
    byte_size: NonNegativeInt
    sha256: ContentDigest
    fieldnames: tuple[str, ...]
    rows: tuple[LedgerExportRow, ...]
    payload: bytes
    bucket_event_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _metadata_describes_the_payload(self) -> Self:
        """Refuse a result whose metadata contradicts the bytes it carries.

        These seven fields are redeclared here independently of
        :class:`~application.export.tabular.TabularExportResult`, which produces them,
        so this copy could disagree with its own payload even when the
        producer's did not. The export action anchors ``row_count``,
        ``byte_size`` and ``sha256`` into a durable
        ``LEDGER_TRANSACTION_EXPORTED`` bucket event, where a false value
        outlives the payload that would disprove it.

        Verified through the export package's one
        :func:`~application.export.tabular.verify_export_metadata` contract rather
        than a second local re-derivation.

        Raises:
            ExportFieldError: A metadata value disagrees with the payload.
        """
        verify_export_metadata(
            payload=self.payload,
            export_format=self.export_format,
            byte_size=self.byte_size,
            sha256=self.sha256,
            media_type=self.media_type,
            filename_extension=self.filename_extension,
            row_count=self.row_count,
        )
        return self


__all__ = [
    "BULK_CLASSIFY_ALLOWED_COLUMNS",
    "ApplyRulesAppliedRow",
    "ApplyRulesResult",
    "BulkClassifyFailure",
    "BulkClassifyResult",
    "BulkClassifyRow",
    "LedgerCatalogueResetReport",
    "LedgerExportCommand",
    "LedgerExportResult",
    "LedgerExportRow",
    "LedgerImportDiagnosticReport",
    "LedgerImportOperationResult",
    "LedgerRemovalBlocker",
    "LedgerReviewQuery",
    "LedgerReviewQueryResult",
    "LedgerReviewRow",
    "LedgerSourceImportCommand",
    "LedgerSourceImportResult",
    "LedgerSourceValidationReport",
    "LedgerSourceVerificationReport",
    "LedgerStatusReport",
    "LedgerTransactionPayload",
    "LedgerTransactionRemovalReport",
    "LedgerTransactionResultPayload",
    "LedgerTransactionReviewPayload",
    "LedgerTransactionTrackingPayload",
    "ManualLedgerTransactionCommand",
    "ManualLedgerTransactionPatch",
    "ManualLedgerTransactionResult",
    "MergeTransactionsResult",
    "SplitChildCommand",
    "SplitTransactionResult",
]
