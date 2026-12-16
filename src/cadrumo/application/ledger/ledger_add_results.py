"""Canonical successful and refused result projection for manual ledger addition."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.errors.error_codes import resolve_error_message
from ...core.errors.hierarchy import CadrumoError
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.gross_validation import GROSS_REFUSAL_GUIDANCE_LOCALE_KEYS
from ..operations.models import OperationTerminalReceipt
from ..user_profile.access_errors import ProfileAccessRefusedError
from .ledger_add_contracts import (
    LEDGER_ADD_OPERATION_DEFINITION_ID,
    LEDGER_ADD_VALIDATION_REFUSAL_CODE,
    MAX_LEDGER_ADD_EVENT_IDS,
    MAX_LEDGER_ADD_VALIDATION_MESSAGES,
    LedgerAddExecutionResult,
    LedgerAddOperationResult,
    LedgerAddValidationMessages,
)
from .manual_read import ledger_transaction_result_payload
from .models import LedgerTransactionResultPayload
from .transaction_projection import LedgerTransactionProjection
from .validation_messages import registered_refusal_cause


def _field_guidance(cause: CadrumoError, *, locale: str | None) -> tuple[str, ...]:
    """Say the field-naming sentences a gross refusal's context calls for.

    ledger.add answers callers that read only its text, such as an MCP client,
    so a refusal a declared field would settle is followed by the sentences that
    name that field, its accepted values and the retención's route. The words
    come from the catalogue; every identifier is a context token.
    """
    context = cause.context or {}
    interpolation = {key: value for key, value in context.items() if key.isidentifier()}
    return tuple(
        tr(locale_key, locale=locale, **interpolation)
        for context_key, locale_key in GROSS_REFUSAL_GUIDANCE_LOCALE_KEYS.items()
        if context.get(context_key)
    )


def _registered_words(cause: CadrumoError, *, locale: str | None) -> str:
    """Say a registered refusal in the request's language, with the fields that would settle it."""
    return " ".join((resolve_error_message(cause, locale=locale).strip(), *_field_guidance(cause, locale=locale)))


def _validation_message(item: ErrorDetails, *, locale: str | None) -> str:
    """Say one Pydantic entry: a registered refusal through its catalogue words, any other by its own text."""
    cause = registered_refusal_cause(item)
    if cause is not None:
        return _registered_words(cause, locale=locale)
    return item.get("msg", "invalid value").removeprefix("Value error, ").strip()


def build_ledger_add_validation_messages(error: Exception, *, locale: str | None = None) -> LedgerAddValidationMessages:
    """Retain bounded validation messages without error context.

    ``locale`` names the language a registered refusal is said in; without it
    the process language speaks.
    """
    if isinstance(error, ValidationError):
        messages: tuple[str, ...] = tuple(
            _validation_message(item, locale=locale)
            for item in error.errors(include_input=False, include_url=False)[:MAX_LEDGER_ADD_VALIDATION_MESSAGES]
        )
    elif isinstance(error, CadrumoError):
        messages = (_registered_words(error, locale=locale) or "ledger add input is invalid",)
    else:
        messages = (resolve_error_message(error).strip() or "ledger add input is invalid",)
    bounded = tuple(message[:2048] for message in messages if message.strip())
    return bounded[:MAX_LEDGER_ADD_VALIDATION_MESSAGES] or ("ledger add input is invalid",)


def build_ledger_add_operation_result(
    profile_id: UUID,
    result: object,
    *,
    advisory_input_inert: bool,
    advisory_sector_unmatched: bool,
    advisory_input_classification: str | None,
    advisory_sector_id: str | None,
    language: OutputLanguage,
    authority: GovernedFactSource,
) -> LedgerAddOperationResult:
    """Project the canonical writer result with exact profile and advisory facts."""
    from .models import ManualLedgerTransactionResult

    if not isinstance(result, ManualLedgerTransactionResult):
        raise TransactionValidationError("ledger add returned no canonical transaction receipt")
    canonical: LedgerTransactionResultPayload = ledger_transaction_result_payload(result, authority=authority)
    if (
        canonical.bucket_id != str(profile_id)
        or result.ref.bucket_id != canonical.bucket_id
        or result.ref.transaction_id != canonical.transaction_id
        or result.transaction.transaction_id != canonical.transaction_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    if len(result.bucket_event_ids) > MAX_LEDGER_ADD_EVENT_IDS:
        raise TransactionValidationError("ledger add returned too many event identifiers")
    return LedgerAddOperationResult.created(
        profile_id,
        transaction=LedgerTransactionProjection.from_payload(canonical.transaction, language=language),
        review_status=canonical.review_status,
        bucket_event_ids=result.bucket_event_ids,
        advisory_input_classification=advisory_input_classification,
        advisory_input_classification_inert=advisory_input_inert,
        advisory_sector_id=advisory_sector_id,
        advisory_sector_unmatched=advisory_sector_unmatched,
    )


def project_ledger_add_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release a matching successful add result or its bounded refusal detail."""
    if (
        type(result) is not LedgerAddExecutionResult
        or receipt.identity.definition_id != LEDGER_ADD_OPERATION_DEFINITION_ID
    ):
        raise ValueError("invalid ledger add result or terminal receipt")
    if receipt.identity.subject_ref != profile_operation_subject(str(result.profile_id)):
        raise ValueError("ledger add result belongs to another subject")
    if result.outcome == "created":
        return _project_created_ledger_add_result(result, receipt)
    return _project_refused_ledger_add_result(result, receipt)


def _project_created_ledger_add_result(
    result: LedgerAddExecutionResult,
    receipt: OperationTerminalReceipt,
) -> LedgerAddOperationResult:
    projected = result.result
    if (
        receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.diagnostic_ref is not None
        or projected is None
        or receipt.effect is not (OperationEffect.UPDATED if projected.bucket_event_ids else OperationEffect.NONE)
    ):
        raise ValueError("ledger add success has an incompatible terminal receipt")
    return projected


def _project_refused_ledger_add_result(
    result: LedgerAddExecutionResult,
    receipt: OperationTerminalReceipt,
) -> LedgerAddOperationResult:
    if (
        receipt.condition is not OperationTerminalCondition.REFUSED
        or receipt.refusal_ref != LEDGER_ADD_VALIDATION_REFUSAL_CODE
        or receipt.refusal_detail_ref is None
        or receipt.diagnostic_ref is not None
        or receipt.effect is not OperationEffect.NONE
        or result.validation_code is None
    ):
        raise ValueError("ledger add validation refusal has an incompatible terminal receipt")
    return LedgerAddOperationResult.validation_refusal(
        result.profile_id,
        code=result.validation_code,
        messages=result.validation_messages,
    )
