"""Canonical typed request and result contracts for manual ledger addition."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from ...core.country_code import CountryCodeAlpha2
from ...core.decimal.grammar import CENT_FRACTION_DIGITS
from ...core.decimal.request_text import RequestDecimalText, canonical_request_decimal
from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.parsing.dates import require_iso8601_date
from ...domain.iva.prorrata import ProrrataReferenceText
from ...domain.transactions.enums import (
    BusinessClassification,
    ManualEntryClassificationToken,
    TransactionDirectionToken,
)
from ...domain.transactions.own_accounts import OwnAccountId
from ..operations.form_field_annotation import form_field_schema
from ..review.filter import LedgerReviewStatus
from .transaction_projection import LedgerTransactionProjection

LEDGER_ADD_VALIDATION_REFUSAL_CODE = "REFUSED_CLI_VALIDATION_BOUNDARY"
LEDGER_ADD_OPERATION_DEFINITION_ID = "ledger.add"
MAX_LEDGER_ADD_EVENT_IDS = 1
MAX_LEDGER_ADD_ATTACHMENTS = 4096
MAX_LEDGER_ADD_VALIDATION_MESSAGES = 32
FILLED_TEXT_PATTERN: Final = r"\S"
"""Text is filled when it holds something besides whitespace: the one test of a filled fact."""
_FILLED_TEXT = re.compile(FILLED_TEXT_PATTERN)


def is_filled_text(value: str | None) -> bool:
    """Return whether ``value`` states anything: not absent, empty or only whitespace."""
    return value is not None and _FILLED_TEXT.search(value) is not None


_AddText = Annotated[str, Field(max_length=4096)]
_AddOptionalText = Annotated[str, Field(max_length=4096)] | None
_AddOptionalDecimalText = RequestDecimalText | None
_ADD_DECIMAL_REFUSAL = (
    "ledger add {field} must use canonical decimal text: digits with an optional point, "
    "no thousands separator, comma or exponent, such as 1234.56"
)
_ADD_CENTS_REFUSAL = (
    "ledger add {field} is an amount in cents and takes at most two decimal places; "
    "a value such as 1.000 reads as a thousands group, so write 1000 or 1.00"
)
_ADD_NEGATIVE_AMOUNT_REFUSAL = (
    "ledger add amount must be a non-negative magnitude; "
    "set the flow with direction (OUTGOING / INCOMING / INTERNAL_TRANSFER), not a negative amount"
)
_AddDateText = Annotated[str, Field(min_length=1, max_length=16)]
_AddOptionalDateText = _AddDateText | None
_AddId = Annotated[str, Field(min_length=1, max_length=256)]
_AddOptionalId = _AddId | None
_AddDirection = TransactionDirectionToken
_AddClassification = ManualEntryClassificationToken
_AddIvaCategory = Annotated[str, Field(min_length=1, max_length=128)] | None
_AddEUMemberState = CountryCodeAlpha2 | None
_AddAttachmentIds = Annotated[
    tuple[Annotated[str, Field(min_length=1, max_length=256)], ...], Field(max_length=MAX_LEDGER_ADD_ATTACHMENTS)
]
_AddEventIds = Annotated[
    tuple[Annotated[str, Field(min_length=1, max_length=128)], ...], Field(max_length=MAX_LEDGER_ADD_EVENT_IDS)
]
_ValidationMessage = Annotated[str, Field(min_length=1, max_length=2048)]
LedgerAddValidationMessages = Annotated[
    tuple[_ValidationMessage, ...], Field(max_length=MAX_LEDGER_ADD_VALIDATION_MESSAGES)
]
LedgerAddSourceJurisdictionCode = Literal["source_jurisdiction_required_irnr", "source_jurisdiction_required_beckham"]
LedgerAddValidationCode = LedgerAddSourceJurisdictionCode | Literal["invalid_command"]


_DIRECTION_CHOICE_LOCALE_KEYS: Final[dict[str, str]] = {
    "INCOMING": "application.ledger.add.choice.direction.incoming",
    "OUTGOING": "application.ledger.add.choice.direction.outgoing",
    "INTERNAL_TRANSFER": "application.ledger.add.choice.direction.internal_transfer",
}
"""The words of each direction token the request takes, by token."""
_CLASSIFICATION_CHOICE_LOCALE_KEYS: Final[dict[str, str]] = {
    "BUSINESS": "application.ledger.add.choice.business_classification.business",
    "PERSONAL": "application.ledger.add.choice.business_classification.personal",
    "MIXED": "application.ledger.add.choice.business_classification.mixed",
    "NOT_YET_PROCESSED": "application.ledger.add.choice.business_classification.not_yet_processed",
}
"""The words of each classification token a person may assign, by token."""


class LedgerAddRequest(BaseModel):
    """Bounded private CLI input; taxpayer-derived values are resolved in the worker.

    A withholding on a ledger row reaches no return by itself: for Modelo 130 and 100 the retención is
    declared on the issued invoice linked to the incoming row, and for Modelo 111 and 115 on the received
    invoice linked to the payment. Record the invoice with ``ledger.invoice.add`` (kind ``issued`` or
    ``received``, ``retention_amount``) and link it to the row with ``ledger.link``.

    ``output_language`` is the language the result's transaction link fields are named in.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: Annotated[UUID, Field(json_schema_extra=form_field_schema(bound="profile"))]
    booked_date: Annotated[
        _AddDateText,
        Field(
            description="The day the movement was booked, as YYYY-MM-DD, the form of every date here.",
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.booked_date"),
        ),
    ]
    amount: Annotated[
        RequestDecimalText,
        Field(
            description=(
                "The size of the movement, never negative: direction says which way the money went. "
                "Every amount here takes at most two decimals."
            ),
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.amount"),
        ),
    ]
    direction: Annotated[
        _AddDirection,
        Field(
            json_schema_extra=form_field_schema(
                label_key="application.ledger.add.field.direction", choice_label_keys=_DIRECTION_CHOICE_LOCALE_KEYS
            )
        ),
    ]
    description: Annotated[
        Annotated[str, Field(min_length=1, max_length=4096, pattern=FILLED_TEXT_PATTERN)],
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.description")),
    ]
    value_date: Annotated[
        _AddOptionalDateText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.value_date")),
    ] = None
    operation_date: Annotated[
        _AddOptionalDateText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.operation_date")),
    ] = None
    accrual_date: Annotated[
        _AddOptionalDateText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.accrual_date")),
    ] = None
    currency: Annotated[
        Annotated[str, Field(min_length=1, max_length=16)],
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.currency")),
    ] = "EUR"
    counterparty: Annotated[
        _AddOptionalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.counterparty")),
    ] = None
    business_classification: Annotated[
        _AddClassification,
        Field(
            json_schema_extra=form_field_schema(
                label_key="application.ledger.add.field.business_classification",
                choice_label_keys=_CLASSIFICATION_CHOICE_LOCALE_KEYS,
            )
        ),
    ] = BusinessClassification.NOT_YET_PROCESSED.value
    business_pct: Annotated[
        _AddOptionalDecimalText,
        Field(
            description="The share used for the activity, as a fraction from 0 to 1, for example 0.5 for half.",
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.business_pct"),
        ),
    ] = None
    category_id: Annotated[
        _AddOptionalId,
        Field(
            description=(
                "Spending category, one of the `spending_category` values `ledger.entry-options` lists; irpf_category "
                "and deduction_fact_kind take the values it lists under their own names. The figures of an outgoing "
                "payment settled net of an IRPF withholding agree only under a net-paid category_id paired with its "
                "irpf_category; otherwise the movement is recorded, but every declaration leaves it out. The "
                "`categories` query of the `authority` tool lists the pairs."
            ),
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.category_id"),
        ),
    ] = None
    taxable_base: Annotated[
        _AddOptionalDecimalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.taxable_base")),
    ] = None
    iva_rate: Annotated[
        _AddOptionalDecimalText,
        Field(
            description="IVA rate as a decimal fraction, for example 0.21 for 21%; a percentage such as 21 is refused.",
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.iva_rate"),
        ),
    ] = None
    iva_amount: Annotated[
        _AddOptionalDecimalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.iva_amount")),
    ] = None
    taxable_base_eur: Annotated[
        _AddOptionalDecimalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.taxable_base_eur")),
    ] = None
    iva_amount_eur: Annotated[
        _AddOptionalDecimalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.iva_amount_eur")),
    ] = None
    recargo_amount_eur: Annotated[
        _AddOptionalDecimalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.recargo_amount_eur")),
    ] = None
    iva_category: Annotated[
        _AddIvaCategory,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.iva_category")),
    ] = None
    deduction_fact_kind: Annotated[
        Annotated[str, Field(max_length=128)] | None,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.deduction_fact_kind")),
    ] = None
    investment_asset_id: Annotated[
        _AddOptionalId,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.investment_asset_id")),
    ] = None
    iva_vehicle_use: Annotated[
        Annotated[str, Field(max_length=128)] | None,
        Field(
            description=(
                "What the movement's vehicle is used for, one of the `iva_vehicle_use` values "
                "`ledger.entry-options` lists."
            )
        ),
    ] = None
    regularized_year: Annotated[str, Field(max_length=16)] | None = None
    """The earlier ejercicio the movement regularises, written with four digits."""
    counterparty_country: Annotated[
        CountryCodeAlpha2 | None,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.counterparty_country")),
    ] = None
    counterparty_identification_state: Annotated[
        _AddEUMemberState,
        Field(
            json_schema_extra=form_field_schema(
                label_key="application.ledger.add.field.counterparty_identification_state"
            )
        ),
    ] = None
    arrendamiento_ref: Annotated[
        Annotated[str, Field(max_length=64)] | None,
        Field(
            json_schema_extra=form_field_schema(
                label_key="application.ledger.add.field.arrendamiento_ref", entry_option_family="rental_lease"
            )
        ),
    ] = None
    inmueble_ref: Annotated[
        Annotated[str, Field(max_length=64)] | None,
        Field(
            json_schema_extra=form_field_schema(
                label_key="application.ledger.add.field.inmueble_ref", entry_option_family="rental_property"
            )
        ),
    ] = None
    gasto_capital_inmobiliario: Annotated[
        Annotated[str, Field(max_length=128)] | None,
        Field(
            json_schema_extra=form_field_schema(
                label_key="application.ledger.add.field.gasto_capital_inmobiliario",
                entry_option_family="gasto_capital_inmobiliario",
            )
        ),
    ] = None
    posicion_ref: Annotated[str, Field(max_length=64)] | None = None
    concepto_capital_mobiliario: Annotated[
        Annotated[str, Field(max_length=128)] | None,
        Field(
            description=(
                "What the movement is within its savings position, one of the `concepto_capital_mobiliario` values "
                "`ledger.entry-options` lists; it needs posicion_ref."
            )
        ),
    ] = None
    recargo_amount: Annotated[
        _AddOptionalDecimalText,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.recargo_amount")),
    ] = None
    irpf_category: Annotated[
        _AddOptionalText,
        Field(
            description=(
                "IRPF withholding category, which explains an amount below the sum of the declared base, IVA "
                "and recargo."
            ),
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.irpf_category"),
        ),
    ] = None
    usage_ratio_id: Annotated[
        _AddOptionalId,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.usage_ratio_id")),
    ] = None
    prorrata_reference: Annotated[
        ProrrataReferenceText | None,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.prorrata_reference")),
    ] = None
    art_104_tres_exclusion: Annotated[
        Annotated[str, Field(max_length=128)] | None,
        Field(
            description=(
                "Why the operation stays out of the prorrata percentage, one of the `art_104_tres_exclusion` values "
                "`ledger.entry-options` lists."
            ),
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.art_104_tres_exclusion"),
        ),
    ] = None
    input_classification: Annotated[
        Annotated[str, Field(max_length=128)] | None,
        Field(
            description=(
                "How the purchase is used under prorrata especial, one of the `input_classification` values "
                "`ledger.entry-options` lists."
            ),
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.input_classification"),
        ),
    ] = None
    prorrata_sector: Annotated[
        Annotated[str, Field(max_length=64)] | None,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.prorrata_sector")),
    ] = None
    purchase_invoice_evidence_id: Annotated[
        _AddOptionalId,
        Field(
            json_schema_extra=form_field_schema(label_key="application.ledger.add.field.purchase_invoice_evidence_id")
        ),
    ] = None
    attachment_ids: _AddAttachmentIds = ()
    notes: Annotated[
        _AddText, Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.notes"))
    ] = ""
    actor: Annotated[str, Field(max_length=64)] | None = None
    idempotency_key: Annotated[str, Field(max_length=256)] | None = None
    source_jurisdiction: Annotated[
        Annotated[str, Field(max_length=16)] | None,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.source_jurisdiction")),
    ] = None
    own_account_id: Annotated[
        OwnAccountId | None,
        Field(json_schema_extra=form_field_schema(label_key="application.ledger.add.field.own_account_id")),
    ] = None
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE

    @field_validator("booked_date", "value_date", "operation_date", "accrual_date")
    @classmethod
    def _extended_iso_dates(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parsed = require_iso8601_date(value)
        except ValueError:
            raise ValueError("ledger add dates must use YYYY-MM-DD") from None
        if parsed.isoformat() != value.strip():
            raise ValueError("ledger add dates must use YYYY-MM-DD")
        return value

    @field_validator(
        "amount",
        "business_pct",
        "taxable_base",
        "iva_rate",
        "iva_amount",
        "recargo_amount",
        "taxable_base_eur",
        "iva_amount_eur",
        "recargo_amount_eur",
    )
    @classmethod
    def _canonical_decimal_inputs(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        field_name = info.field_name or "amount"
        is_amount = field_name == "amount"
        # Only euro amounts are held to cents; a share or a rate keeps the fraction digits it has (0.052).
        cents = None if field_name in {"business_pct", "iva_rate"} else CENT_FRACTION_DIGITS
        return canonical_request_decimal(
            value,
            field_name=field_name,
            signed=not is_amount,
            max_fraction_digits=cents,
            refusal=_ADD_DECIMAL_REFUSAL,
            negative_refusal=_ADD_NEGATIVE_AMOUNT_REFUSAL if is_amount else None,
            fraction_refusal=None if cents is None else _ADD_CENTS_REFUSAL,
        )


class LedgerAddOperationResult(BaseModel):
    """Bounded successful add receipt or a refusal proven before the write call."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["created", "validation_error"]
    profile_id: UUID
    transaction: LedgerTransactionProjection | None = None
    review_status: LedgerReviewStatus | None = None
    bucket_event_ids: _AddEventIds = ()
    advisory_input_classification: _AddOptionalText = None
    advisory_input_classification_inert: bool = False
    advisory_sector_id: Annotated[str, Field(max_length=64)] | None = None
    advisory_sector_unmatched: bool = False
    validation_code: LedgerAddValidationCode | None = None
    validation_messages: LedgerAddValidationMessages = ()

    @classmethod
    def validation_refusal(
        cls,
        profile_id: UUID,
        *,
        code: LedgerAddValidationCode,
        messages: tuple[str, ...] = (),
    ) -> LedgerAddOperationResult:
        """Build a bounded refusal projection after validation and before writing."""
        return cls(
            outcome="validation_error",
            profile_id=profile_id,
            validation_code=code,
            validation_messages=messages or ("ledger add input is invalid",),
        )

    @classmethod
    def created(
        cls,
        profile_id: UUID,
        *,
        transaction: LedgerTransactionProjection,
        review_status: LedgerReviewStatus,
        bucket_event_ids: tuple[str, ...],
        advisory_input_classification: str | None = None,
        advisory_input_classification_inert: bool = False,
        advisory_sector_id: str | None = None,
        advisory_sector_unmatched: bool = False,
    ) -> LedgerAddOperationResult:
        """Build a successful transaction projection with its worker-resolved advisories."""
        return cls(
            outcome="created",
            profile_id=profile_id,
            transaction=transaction,
            review_status=review_status,
            bucket_event_ids=bucket_event_ids,
            advisory_input_classification=advisory_input_classification,
            advisory_input_classification_inert=advisory_input_classification_inert,
            advisory_sector_id=advisory_sector_id,
            advisory_sector_unmatched=advisory_sector_unmatched,
        )

    @model_validator(mode="after")
    def _complete_selected_outcome(self) -> LedgerAddOperationResult:
        if self.outcome == "created":
            _validate_ledger_add_created(self)
        else:
            _validate_ledger_add_refusal(self)
        return self


def _validate_ledger_add_created(result: LedgerAddOperationResult) -> None:
    if (
        result.transaction is None
        or result.review_status is None
        or result.validation_code is not None
        or result.validation_messages
        or (result.advisory_input_classification_inert and result.advisory_input_classification is None)
        or (result.advisory_sector_unmatched and result.advisory_sector_id is None)
    ):
        raise ValueError("created ledger add receipt is incomplete")


def _validate_ledger_add_refusal(result: LedgerAddOperationResult) -> None:
    if (
        result.transaction is not None
        or result.review_status is not None
        or result.bucket_event_ids
        or result.advisory_input_classification is not None
        or result.advisory_input_classification_inert
        or result.advisory_sector_id is not None
        or result.advisory_sector_unmatched
        or result.validation_code is None
        or not result.validation_messages
    ):
        raise ValueError("ledger add validation result must contain no transaction or effect")


class LedgerAddExecutionResult(BaseModel):
    """Secure worker operand for success or a bounded pre-write refusal."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    outcome: Literal["created", "validation_error"]
    profile_id: UUID
    result: LedgerAddOperationResult | None = None
    validation_code: LedgerAddValidationCode | None = None
    validation_messages: LedgerAddValidationMessages = ()

    @model_validator(mode="after")
    def _complete_selected_outcome(self) -> LedgerAddExecutionResult:
        if self.outcome == "created":
            _validate_ledger_add_execution_created(self)
        else:
            _validate_ledger_add_execution_refusal(self)
        return self


def _validate_ledger_add_execution_created(result: LedgerAddExecutionResult) -> None:
    if (
        result.result is None
        or result.result.outcome != "created"
        or result.result.profile_id != result.profile_id
        or result.validation_code is not None
        or result.validation_messages
    ):
        raise ValueError("created ledger add execution requires its matching result")


def _validate_ledger_add_execution_refusal(result: LedgerAddExecutionResult) -> None:
    if result.result is not None or result.validation_code is None or not result.validation_messages:
        raise ValueError("ledger add refusal requires only bounded validation facts")
