"""Canonical private requests and public receipts for registered invoice addition."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.aggregation import IntracomOperationType
from ...core.country_code import CountryCodeAlpha2
from ...core.errors.hierarchy import CadrumoError
from ...core.external_constants import OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.parsing.codes import IsoCurrencyCodeText
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.iva_rate_kind_catalogue import IvaRateKindCatalogue
from ...domain.invoices.business_premises import (
    BusinessPremisesLease,
    business_premises_lease_from_inputs,
)
from ...domain.invoices.enums import IvaRate
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.invoices.figures import figure_refusal, line_rate_undeclared_finding
from ...domain.invoices.models import InvoiceLine
from ...domain.invoices.party_limits import INVOICE_COUNTERPARTY_NAME_MAX_LENGTH
from ...domain.iva.schema import InvoiceKind, IvaRateKind
from ..operations.error_detail import MAX_OPERATION_ERROR_WORDS_LENGTH
from ..operations.models import OperationTerminalReceipt, require_succeeded_receipt_references
from ..operations.public_scalar import PublicDecimal, require_stated_decimal
from .catalogue_read_projection import CatalogueInvoiceSnapshot

INVOICE_ADD_OPERATION_DEFINITION_ID = "ledger.invoice.add"
INVOICE_ADD_VALIDATION_REFUSAL_CODE = "REFUSED_INVOICE_ADD_VALIDATION"

INVOICE_NUMBER_RECORDED_LOCALE_KEY = "application.invoices.creation.errors.invoice_number_already_recorded"
"""The words of the refusal for a number this issuer already used, whatever the currency or date."""

type InvoiceAddValidationCode = Literal["invalid_invoice", "duplicate_invoice", "invoice_number_already_recorded"]
"""Why an add was refused as a validation outcome; the last two name the stored invoice they met."""


def validation_refusal_names_stored_invoice(code: InvoiceAddValidationCode | None) -> bool:
    """Whether a refusal with ``code`` carries the id of the stored invoice it met."""
    return code == "duplicate_invoice" or code == "invoice_number_already_recorded"


INVOICE_LINE_DESCRIPTION_MAX_LENGTH = 4096

DeclaredFxRate = Annotated[
    PublicDecimal | None,
    Field(
        description=(
            "Euros per one unit of currency, stated by the person, for example the rate the invoice prints. "
            "Omitted, the rate is the European Central Bank euro reference rate for the devengo date (the "
            "operation date, else the issue date), or the last one published before it: the official rate "
            "(Ley 46/1998 art. 36) that LIVA art. 79.Once and RD 1619/2012 art. 12 apply. The reply's fx_rate, "
            "fx_rate_date and fx_rate_source (ecb_reference or operator_declared) state the rate used."
        )
    ),
]
"""The one wire definition of a stated exchange rate, shared by add, update and preview."""


# LIVA art. 92 lets a taxpayer deduct only the cuotas accrued in the Spanish territory, so a foreign VAT is cost.
LINE_IVA_RATE_DESCRIPTION: Final = (
    "The line's Spanish IVA rate as one of the slots payload_vocabulary lists in the describe reply when you pass "
    "vocabulary=true, never a percentage. A foreign VAT has no slot, since it is not Spanish IVA: state the line as "
    "NOT_SUBJECT with iva_amount 0, the foreign tax inside unit_price and subtotal, and an iva_category that is not "
    "subject, such as operacion_no_sujeta for a service or purchase located outside Spain."
)
"""The one wire description of a line's rate, shared by add and preview."""


class InvoiceAddValidationRefusedError(CadrumoError):
    """An invoice the add operation refused as invalid or duplicate.

    The executor records this refusal as operation evidence under
    :data:`INVOICE_ADD_VALIDATION_REFUSAL_CODE`; this class is that code's
    registered failure, so the code resolves to its category and message.
    """


class InvoiceAddLine(BaseModel):
    """Closed JSON-safe line input resolved into a dated canonical line by the worker."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    key: str | None = Field(default=None, min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=INVOICE_LINE_DESCRIPTION_MAX_LENGTH)
    quantity: PublicDecimal
    unit_price: PublicDecimal
    subtotal: PublicDecimal
    iva_rate: str = Field(min_length=1, max_length=128, description=LINE_IVA_RATE_DESCRIPTION)
    iva_amount: PublicDecimal
    spending_category_id: str | None = Field(default=None, max_length=128)
    oss_rate_kind: str | None = Field(default=None, max_length=128)

    _stated_decimals = field_validator("*")(require_stated_decimal)

    @classmethod
    def from_invoice_line(cls, line: InvoiceLine) -> InvoiceAddLine:
        """Copy one parsed CLI line into its closed secure-reference wire form."""
        return cls(
            description=line.description,
            quantity=PublicDecimal(decimal=str(line.quantity)),
            unit_price=PublicDecimal(decimal=str(line.unit_price)),
            subtotal=PublicDecimal(decimal=str(line.subtotal)),
            iva_rate=str(line.iva_rate),
            iva_amount=PublicDecimal(decimal=str(line.iva_amount)),
            spending_category_id=line.spending_category_id,
            oss_rate_kind=None if line.oss_rate_kind is None else str(line.oss_rate_kind),
        )

    def to_invoice_line(
        self,
        *,
        rate_slots: tuple[IvaRate, ...],
        rate_kind_catalogue: IvaRateKindCatalogue | None,
    ) -> InvoiceLine:
        """Project tokens from already-resolved catalogues and refuse unknown input."""
        iva_rate = next((slot for slot in rate_slots if str(slot) == self.iva_rate), None)
        if iva_rate is None:
            raise figure_refusal(line_rate_undeclared_finding(self.iva_rate))
        oss_rate_kind: IvaRateKind | None = None
        if self.oss_rate_kind is not None:
            normalized_kind = self.oss_rate_kind.strip()
            oss_rate_kind = (
                None
                if rate_kind_catalogue is None
                else next(
                    (
                        definition.token
                        for definition in rate_kind_catalogue.definitions
                        if str(definition.token) == normalized_kind
                    ),
                    None,
                )
            )
            if oss_rate_kind is None:
                raise InvoiceValidationError(
                    "invoice line OSS rate kind is not declared by the active registry",
                    context={"fields": ("oss_rate_kind",)},
                )
        return InvoiceLine(
            description=self.description,
            quantity=Decimal(self.quantity.decimal),
            unit_price=Decimal(self.unit_price.decimal),
            subtotal=Decimal(self.subtotal.decimal),
            iva_rate=iva_rate,
            iva_amount=Decimal(self.iva_amount.decimal),
            spending_category_id=self.spending_category_id,
            oss_rate_kind=oss_rate_kind,
        )


class InvoiceAddBusinessPremisesLease(BaseModel):
    """Strict invoice-add transport; domain owns normalization and invariants."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    situacion_inmueble: str | None = Field(default=None, min_length=1)
    referencia_catastral: str | None = Field(default=None, max_length=32)

    @classmethod
    def from_inputs(
        cls,
        *,
        lease_selected: bool,
        situacion_inmueble: str | None,
        referencia_catastral: str | None,
    ) -> InvoiceAddBusinessPremisesLease | None:
        """Carry the operator's typed premises facts to the worker, which reads the situation."""
        if lease_selected:
            return cls(situacion_inmueble=situacion_inmueble, referencia_catastral=referencia_catastral)
        if situacion_inmueble is not None or referencia_catastral is not None:
            raise InvoiceValidationError("premises facts require the business-premises lease choice")
        return None

    @classmethod
    def from_domain(
        cls,
        lease: BusinessPremisesLease | None,
    ) -> InvoiceAddBusinessPremisesLease | None:
        """Project an already-normalized domain value into the operation wire shape."""
        if lease is None:
            return None
        return cls(
            situacion_inmueble=None if lease.situacion_inmueble is None else lease.situacion_inmueble.value,
            referencia_catastral=lease.referencia_catastral,
        )

    def to_domain(self, *, authority: GovernedFactSource) -> BusinessPremisesLease:
        """Revalidate Python wire types, then delegate facts to the domain owner."""
        validated = InvoiceAddBusinessPremisesLease.model_validate(
            {
                "situacion_inmueble": self.situacion_inmueble,
                "referencia_catastral": self.referencia_catastral,
            },
            strict=True,
        )
        return validated._construct_domain(authority=authority)

    def _construct_domain(self, *, authority: GovernedFactSource) -> BusinessPremisesLease:
        """Use the canonical domain factory for lease normalization and validity."""
        lease = business_premises_lease_from_inputs(
            lease_selected=True,
            situacion_inmueble=self.situacion_inmueble,
            referencia_catastral=self.referencia_catastral,
            authority=authority,
        )
        if lease is None:
            raise InvoiceValidationError("selected premises facts did not produce a lease")
        return lease


class InvoiceAddRequest(BaseModel):
    """Private exact-profile request matching the rich direct-add command."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    kind: InvoiceKind
    counterparty_name: str = Field(min_length=1, max_length=INVOICE_COUNTERPARTY_NAME_MAX_LENGTH)
    counterparty_tax_id: str | None = None
    counterparty_country: CountryCodeAlpha2
    invoice_number: str = Field(min_length=1)
    issued_at: date
    taxable_base: PublicDecimal | None = None
    iva_rate: PublicDecimal | None = None
    currency: IsoCurrencyCodeText
    notes: str = ""
    iva_category: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description=(
            "The IVA category of the invoice. The accepted values are listed in the payload_vocabulary "
            "member of this operation's describe reply, in pages: pass vocabulary_limit (1–20) to get one, "
            "and vocabulary_cursor for the next."
        ),
    )
    operation_type: IntracomOperationType | None = None
    operation_date: date | None = None
    retention_rate: PublicDecimal | None = Field(
        default=None,
        description=(
            "The IRPF retención as a fraction of the base, never a percentage: 0.15 means 15 %. "
            "It lies between 0 and 1, needs retention_amount stated with it, and retention_amount "
            "equals the base times this fraction within one cent."
        ),
    )
    retention_amount: PublicDecimal | None = None
    invoice_class: str | None = Field(default=None, min_length=1, max_length=64)
    series: str | None = None
    rectifies_invoice_number: str | None = None
    #: The facts a factura rectificativa states, as the stable tokens fact 0141
    #: declares and the invoice's own boundary projects. The request carries
    #: text rather than a projected token because the worker owns the dated
    #: authority this profile is pinned to, and it carries each fact
    #: independently because a rectificativa may reach the catalogue stating
    #: only some of them.
    rectification_method: str | None = Field(default=None, min_length=1, max_length=128)
    rectification_cause: str | None = Field(default=None, min_length=1, max_length=128)
    rectification_direction: str | None = Field(default=None, min_length=1, max_length=128)
    #: When the recipient received the rectificativa (LIVA art. 114.Dos); a
    #: received-side fact the invoice refuses on an issued one.
    document_received_on: date | None = None
    #: The elections and the attestation LIVA art. 89.Cinco, art. 114.Dos and
    #: art. 80.Tres leave the taxpayer. Each is recorded, never made: the
    #: declaration refuses naming the one it needs rather than choosing a
    #: route. The elections travel as stable tokens and each elected period as
    #: the canonical ``"YYYY <code>"`` display form of
    #: :class:`~cadrumo.core.period.Period`, which the boundary parses; a
    #: combined calendar string is refused there.
    issuer_increase_election: str | None = Field(default=None, min_length=1, max_length=128)
    issuer_minoracion_election: str | None = Field(default=None, min_length=1, max_length=128)
    issuer_minoracion_regularisation_period: str | None = Field(default=None, min_length=1, max_length=32)
    recipient_increase_period: str | None = Field(default=None, min_length=1, max_length=32)
    art_80_tres_obligations_attested: bool | None = None
    exercised_deduction_period: str | None = Field(default=None, min_length=1, max_length=32)
    recargo_amount: PublicDecimal | None = None
    business_premises_lease: InvoiceAddBusinessPremisesLease | None = None
    lines: tuple[InvoiceAddLine, ...] = ()
    #: The euro value of one unit of ``currency`` the operator states was in
    #: force at the invoice date; it wins over the published rate.
    declared_fx_rate: DeclaredFxRate = None
    #: The cuota the invoice prints for ``taxable_base`` at ``iva_rate``
    #: (RD 1619/2012 art. 6.1.j); kept as printed within a cent of base x rate.
    iva_amount: PublicDecimal | None = None
    #: The total the invoice prints, a check on the figures the record keeps.
    total: PublicDecimal | None = None

    _stated_decimals = field_validator("*")(require_stated_decimal)

    @model_validator(mode="after")
    def _line_keys_unique(self) -> InvoiceAddRequest:
        keys = [line.key for line in self.lines if line.key is not None]
        if len(set(keys)) != len(keys):
            raise ValueError("invoice line keys must be unique")
        return self

    @model_validator(mode="after")
    def _line_input_shape(self) -> InvoiceAddRequest:
        if self.lines and (self.taxable_base is not None or self.iva_rate is not None):
            raise ValueError("structured invoice lines cannot be combined with taxable_base or iva_rate")
        if self.lines and self.iva_amount is not None:
            raise ValueError("structured invoice lines state their own cuota")
        if not self.lines and self.taxable_base is None:
            raise ValueError("taxable_base is required when structured invoice lines are not supplied")
        return self


class InvoiceAddResult(BaseModel):
    """Safe creation receipt or bounded pre-write refusal detail."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["created", "validation_error"]
    profile_id: UUID
    invoice: CatalogueInvoiceSnapshot | None = None
    invoice_id: str | None = None
    bucket_event_ids: tuple[str, ...] = Field(default=(), max_length=1)
    euro_value_pending: bool = False
    simplificada_tax_id_advisory_required: bool = False
    validation_code: InvoiceAddValidationCode | None = None
    #: The finished sentence a frontend shows for a refusal, worded by the
    #: operation error detail's rules, and the language it is in.
    refusal_words: str | None = Field(default=None, min_length=1, max_length=MAX_OPERATION_ERROR_WORDS_LENGTH)
    refusal_words_language: OutputLanguage | None = None
    #: The draft fields the refusing rule concerns, by record field name, so a
    #: frontend can point at the input to correct; empty when no rule names one.
    refusal_fields: tuple[str, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def _complete_outcome(self) -> InvoiceAddResult:
        if self.outcome == "created":
            _require_created_invoice_result(self)
        else:
            _require_invoice_validation_refusal(self)
        return self

    @classmethod
    def validation_refusal(
        cls,
        profile_id: UUID,
        *,
        code: InvoiceAddValidationCode,
        invoice_id: str | None = None,
        words: tuple[str, OutputLanguage] | None = None,
        fields: tuple[str, ...] = (),
    ) -> InvoiceAddResult:
        """Build a safe detail for a deterministic refusal before invoice creation, with its served sentence."""
        return cls(
            outcome="validation_error",
            profile_id=profile_id,
            invoice_id=invoice_id,
            validation_code=code,
            refusal_words=None if words is None else words[0],
            refusal_words_language=None if words is None else words[1],
            refusal_fields=fields,
        )

    @classmethod
    def created(
        cls,
        profile_id: UUID,
        *,
        invoice: CatalogueInvoiceSnapshot,
        bucket_event_ids: tuple[str, ...],
        euro_value_pending: bool,
        simplificada_tax_id_advisory_required: bool,
    ) -> InvoiceAddResult:
        """Build a successful invoice receipt with worker-resolved advisories."""
        return cls(
            outcome="created",
            profile_id=profile_id,
            invoice=invoice,
            invoice_id=invoice.invoice_id,
            bucket_event_ids=bucket_event_ids,
            euro_value_pending=euro_value_pending,
            simplificada_tax_id_advisory_required=simplificada_tax_id_advisory_required,
        )


class InvoiceAddExecutionResult(BaseModel):
    """Private secure operand whose public value is correlated with settlement."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: InvoiceAddResult


def project_invoice_add_result(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    /,
) -> InvoiceAddResult:
    """Release only a created invoice or a typed validation refusal with a matching receipt."""
    if type(result) is not InvoiceAddExecutionResult:
        raise ValueError("invalid invoice-add execution result")
    private = InvoiceAddExecutionResult.model_validate(result.model_dump(mode="python"), strict=True)
    public = private.result
    _require_invoice_add_receipt_envelope(receipt, public)
    if public.outcome == "created":
        _require_invoice_add_success_receipt(receipt)
    else:
        _require_invoice_add_refusal_receipt(receipt, public)
    return public


def _require_created_invoice_result(result: InvoiceAddResult) -> None:
    if (
        result.invoice is None
        or result.invoice.bucket_id is None
        or result.invoice.bucket_id != str(result.profile_id)
        or len(result.bucket_event_ids) != 1
        or result.invoice_id != result.invoice.invoice_id
        or result.validation_code is not None
        or result.refusal_words is not None
        or result.refusal_words_language is not None
        or result.refusal_fields
    ):
        raise ValueError("created invoice result is incomplete or belongs to another profile")


def _require_invoice_validation_refusal(result: InvoiceAddResult) -> None:
    if (
        result.invoice is not None
        or result.bucket_event_ids
        or result.euro_value_pending
        or result.simplificada_tax_id_advisory_required
        or result.validation_code is None
        or validation_refusal_names_stored_invoice(result.validation_code) != (result.invoice_id is not None)
        or (result.refusal_words is None) != (result.refusal_words_language is None)
    ):
        raise ValueError("invoice validation refusal detail is incomplete")


def _require_invoice_add_receipt_envelope(receipt: OperationTerminalReceipt, result: InvoiceAddResult) -> None:
    if (
        receipt.identity.definition_id != INVOICE_ADD_OPERATION_DEFINITION_ID
        or receipt.identity.subject_ref != profile_operation_subject(str(result.profile_id))
        or receipt.failure_error_code is not None
        or receipt.diagnostic_ref is not None
    ):
        raise ValueError("invoice-add result differs from its terminal receipt")


def _require_invoice_add_success_receipt(receipt: OperationTerminalReceipt) -> None:
    message = "invoice-add success has an incompatible terminal receipt"
    if receipt.condition is not OperationTerminalCondition.SUCCEEDED or receipt.effect is not OperationEffect.UPDATED:
        raise ValueError(message)
    require_succeeded_receipt_references(receipt, message=message)


def _require_invoice_add_refusal_receipt(receipt: OperationTerminalReceipt, result: InvoiceAddResult) -> None:
    if (
        receipt.condition is not OperationTerminalCondition.REFUSED
        or receipt.effect is not OperationEffect.NONE
        or receipt.refusal_ref != INVOICE_ADD_VALIDATION_REFUSAL_CODE
        or receipt.refusal_detail_ref is None
        or receipt.result_ref is not None
        or result.validation_code is None
    ):
        raise ValueError("invoice-add refusal has an incompatible terminal receipt")


__all__ = [
    "INVOICE_ADD_OPERATION_DEFINITION_ID",
    "INVOICE_ADD_VALIDATION_REFUSAL_CODE",
    "INVOICE_LINE_DESCRIPTION_MAX_LENGTH",
    "INVOICE_NUMBER_RECORDED_LOCALE_KEY",
    "LINE_IVA_RATE_DESCRIPTION",
    "InvoiceAddBusinessPremisesLease",
    "InvoiceAddExecutionResult",
    "InvoiceAddLine",
    "InvoiceAddRequest",
    "InvoiceAddResult",
    "InvoiceAddValidationCode",
    "InvoiceAddValidationRefusedError",
    "project_invoice_add_result",
    "validation_refusal_names_stored_invoice",
]
