"""Bounded manual classification result construction and receipt projection."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.external_constants import OutputLanguage
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.iva.schema import IvaExemptionArticle
from ...domain.iva.vehicle_use import IvaVehicleUse
from ...domain.transactions.errors import TransactionValidationError
from ..operations.models import OperationTerminalReceipt
from ..user_profile.access_errors import ProfileAccessRefusedError
from .classify_requests import (
    LEDGER_CLASSIFY_OPERATION_DEFINITION_ID,
)
from .classify_result_contracts import (
    LEDGER_CLASSIFY_MAX_RESULT_JSON_BYTES,
    LEDGER_CLASSIFY_VALIDATION_REFUSAL_CODE,
    LedgerClassifyExecutionResult,
    LedgerClassifyOperationResult,
)
from .manual_read import ledger_transaction_result_payload
from .models import LedgerTransactionResultPayload, ManualLedgerTransactionResult
from .transaction_projection import LedgerTransactionProjection


def _classify_receipt_subject_matches(
    result: LedgerClassifyExecutionResult,
    receipt: OperationTerminalReceipt,
) -> bool:
    return receipt.identity.subject_ref == profile_operation_subject(str(result.profile_id))


def _classify_success_receipt_matches(
    receipt: OperationTerminalReceipt,
    projected: LedgerClassifyOperationResult | None,
) -> bool:
    return (
        receipt.condition is OperationTerminalCondition.SUCCEEDED
        and receipt.diagnostic_ref is None
        and projected is not None
        and receipt.effect is (OperationEffect.UPDATED if projected.bucket_event_ids else OperationEffect.NONE)
    )


def _classify_refusal_receipt_matches(receipt: OperationTerminalReceipt) -> bool:
    return (
        receipt.condition is OperationTerminalCondition.REFUSED
        and receipt.refusal_ref == LEDGER_CLASSIFY_VALIDATION_REFUSAL_CODE
        and receipt.refusal_detail_ref is not None
        and receipt.diagnostic_ref is None
        and receipt.effect is OperationEffect.NONE
    )


def _member_value(member: IvaVehicleUse | IvaExemptionArticle | None) -> str | None:
    return None if member is None else member.value


def _require_exact_identity(
    profile_id: UUID,
    result: ManualLedgerTransactionResult,
    canonical: LedgerTransactionResultPayload,
) -> None:
    """Refuse a result whose profile or transaction identity is not the one asked for."""
    if (
        canonical.bucket_id != str(profile_id)
        or result.ref.bucket_id != canonical.bucket_id
        or result.ref.transaction_id != canonical.transaction_id
        or result.ref.transaction_id != result.transaction.transaction_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def _optional_token_text(token: object | None) -> str | None:
    """Return a registry token's wire text, or ``None`` when the row carries none."""
    return None if token is None else str(token)


def classification_result_from_action(
    profile_id: UUID, result: ManualLedgerTransactionResult, *, language: OutputLanguage, authority: GovernedFactSource
) -> LedgerClassifyOperationResult:
    """Validate exact identity, project canonical output, and enforce its byte bound."""
    canonical: LedgerTransactionResultPayload = ledger_transaction_result_payload(result, authority=authority)
    _require_exact_identity(profile_id, result, canonical)
    projected = LedgerClassifyOperationResult(
        outcome="classified",
        profile_id=profile_id,
        transaction=LedgerTransactionProjection.from_payload(canonical.transaction, language=language),
        deduction_fact_kind=(
            result.transaction.deduction_fact_kind.value
            if (result.transaction.deduction_fact_kind is not None and result.transaction.deduction_fact_kind)
            else None
        ),
        investment_asset_id=result.transaction.investment_asset_id,
        iva_vehicle_use=_member_value(result.transaction.iva_vehicle_use),
        regularized_year=(
            str(result.transaction.regularized_year) if result.transaction.regularized_year is not None else None
        ),
        exemption_article=_member_value(result.transaction.exemption_article),
        arrendamiento_ref=result.transaction.arrendamiento_ref,
        inmueble_ref=result.transaction.inmueble_ref,
        gasto_capital_inmobiliario=_optional_token_text(result.transaction.gasto_capital_inmobiliario),
        posicion_ref=result.transaction.posicion_ref,
        concepto_capital_mobiliario=_optional_token_text(result.transaction.concepto_capital_mobiliario),
        review_status=canonical.review_status,
        bucket_event_ids=result.bucket_event_ids,
    )
    if len(projected.model_dump_json().encode("utf-8")) > LEDGER_CLASSIFY_MAX_RESULT_JSON_BYTES:
        raise TransactionValidationError(
            "ledger classify result exceeds its registered projection bound",
            context={"max_result_bytes": str(LEDGER_CLASSIFY_MAX_RESULT_JSON_BYTES)},
        )
    return projected


def project_classify_operation_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release a matching success projection or bounded validation detail."""
    if (
        type(result) is not LedgerClassifyExecutionResult
        or receipt.identity.definition_id != LEDGER_CLASSIFY_OPERATION_DEFINITION_ID
    ):
        raise ValueError("invalid ledger classify result or terminal receipt")
    if not _classify_receipt_subject_matches(result, receipt):
        raise ValueError("ledger classify result belongs to another subject")
    if result.outcome == "classified":
        projected = result.result
        if projected is None or not _classify_success_receipt_matches(receipt, projected):
            raise ValueError("ledger classify success has an incompatible terminal receipt")
        return projected
    if not _classify_refusal_receipt_matches(receipt):
        raise ValueError("ledger classify validation refusal has an incompatible terminal receipt")
    return LedgerClassifyOperationResult(
        outcome="validation_error",
        profile_id=result.profile_id,
        validation_kind=result.validation_kind,
        validation_messages=result.validation_messages,
    )
