"""CLI transport bridge for exact-profile manual ledger transaction creation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Final
from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.ledger.ledger_add_contracts import (
    LEDGER_ADD_OPERATION_DEFINITION_ID,
    LEDGER_ADD_VALIDATION_REFUSAL_CODE,
    LedgerAddOperationResult,
    LedgerAddRequest,
    LedgerAddValidationCode,
)
from ...application.ledger.transaction_projection import LedgerTransactionProjection
from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language as active_output_language
from ...core.i18n.render import tr
from ...core.iva_deduction_fact import IvaDeductionFactKind
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.parsing.codes import normalise_iso_4217_currency
from ...core.prorrata_exclusions import Art104TresExclusion
from ...domain.iva.schema import EUMemberState, IvaCategory
from ...domain.transactions.enums import (
    BusinessClassification,
    ManualEntryClassificationToken,
    TransactionDirection,
)
from .common import bad

#: The sentence this command words for each condition that obliges the operator
#: to state a source jurisdiction. The application's add refusal names the
#: condition by code; only the sentence is CLI-owned.
SOURCE_JURISDICTION_REFUSAL_LOCALE_KEYS: Final[Mapping[LedgerAddValidationCode, str]] = {
    "source_jurisdiction_required_irnr": "cli.ledger.add.source_jurisdiction_required_irnr",
    "source_jurisdiction_required_beckham": "cli.ledger.add.source_jurisdiction_required_beckham",
}


def handle_add_validation_refusal(
    completed: RegisteredOperationCompletion[LedgerAddOperationResult], profile_id: UUID
) -> None:
    """Handle add validation refusal."""
    projection = completed.projection
    if projection.outcome == "validation_error":
        invalid_refusal = (
            invalid_add_refusal_receipt(completed, profile_id)
            or invalid_add_refusal_shape(projection)
            or invalid_add_refusal_advisories(projection)
        )
        if invalid_refusal:
            raise invalid_completion_error(completed)
        validation_code = projection.validation_code
        refusal_key = None if validation_code is None else SOURCE_JURISDICTION_REFUSAL_LOCALE_KEYS.get(validation_code)
        if refusal_key is not None:
            raise bad(tr(refusal_key))
        detail = "; ".join(projection.validation_messages)
        raise bad(tr("cli.ledger.errors.command_input_invalid", details=detail))


def require_add_success_correlation(
    completed: RegisteredOperationCompletion[LedgerAddOperationResult],
    profile_id: UUID,
    transaction: LedgerTransactionProjection,
    booked_date: str,
    value_date: str | None,
    currency: str,
    amount: str,
    direction: TransactionDirection,
    description: str,
    counterparty: str | None,
    business_classification: BusinessClassification,
    input_classification: str | None,
    prorrata_sector: str | None,
    business_pct: str | None,
) -> None:
    """Require add success correlation."""
    projection = completed.projection
    expected_effect = OperationEffect.UPDATED if projection.bucket_event_ids else OperationEffect.NONE
    try:
        expected_booked_date = date.fromisoformat(booked_date.strip()).isoformat()
        expected_date = date.fromisoformat((value_date or booked_date).strip()).isoformat()
        expected_currency = normalise_iso_4217_currency(currency)
        expected_amount = Decimal(amount.strip())
    except (ValueError, ArithmeticError):
        expected_booked_date = ""
        expected_date = ""
        expected_currency = ""
        expected_amount = Decimal("NaN")
    invalid = (
        invalid_add_success_receipt(completed, profile_id, expected_effect)
        or invalid_added_transaction_amount(
            transaction, expected_booked_date, expected_date, expected_amount, expected_currency
        )
        or invalid_added_transaction_identity(
            transaction, direction, description, counterparty, business_classification
        )
        or invalid_add_success_advisories(projection, input_classification, prorrata_sector)
        or invalid_added_business_fraction(business_pct, business_classification, transaction)
        or (len(projection.bucket_event_ids) > 1)
    )
    if invalid:
        raise invalid_completion_error(completed)


def run_ledger_add(
    ctx: typer.Context,
    *,
    booked_date: str,
    amount: str,
    direction: TransactionDirection,
    description: str,
    value_date: str | None,
    operation_date: str | None = None,
    accrual_date: str | None = None,
    currency: str,
    counterparty: str | None,
    business_classification: BusinessClassification,
    business_pct: str | None,
    category_id: str | None,
    taxable_base: str | None,
    iva_rate: str | None,
    iva_amount: str | None,
    iva_category: IvaCategory | None,
    taxable_base_eur: str | None = None,
    iva_amount_eur: str | None = None,
    recargo_amount_eur: str | None = None,
    deduction_fact_kind: IvaDeductionFactKind | None,
    investment_asset_id: str | None,
    iva_vehicle_use: str | None,
    regularized_year: str | None = None,
    counterparty_country: str | None,
    counterparty_identification_state: EUMemberState | None,
    recargo_amount: str | None,
    irpf_category: str | None,
    usage_ratio_id: str | None,
    prorrata_reference: str | None,
    art_104_tres_exclusion: Art104TresExclusion | None,
    input_classification: str | None,
    prorrata_sector: str | None,
    purchase_invoice_evidence_id: str | None,
    attachment_ids: Sequence[str],
    notes: str,
    actor: str | None,
    idempotency_key: str | None,
    source_jurisdiction: str | None,
    own_account_id: str | None = None,
    arrendamiento: str | None = None,
    inmueble: str | None = None,
    gasto_inmobiliario: str | None = None,
    posicion: str | None = None,
    concepto_capital_mobiliario: str | None = None,
) -> LedgerAddOperationResult:
    """Submit one bounded add request and strictly correlate its terminal receipt."""
    client = bound_profile_client(ctx)
    request = LedgerAddRequest(
        profile_id=client.profile_id,
        output_language=OutputLanguage(active_output_language()),
        booked_date=booked_date,
        amount=amount,
        direction=direction.value,
        description=description,
        value_date=value_date,
        operation_date=operation_date,
        accrual_date=accrual_date,
        currency=currency,
        counterparty=counterparty,
        business_classification=_manual_classification_token(business_classification),
        business_pct=business_pct,
        category_id=category_id,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        taxable_base_eur=taxable_base_eur,
        iva_amount_eur=iva_amount_eur,
        recargo_amount_eur=recargo_amount_eur,
        iva_category=_wire_token(iva_category),
        deduction_fact_kind=_wire_token(deduction_fact_kind),
        investment_asset_id=investment_asset_id,
        iva_vehicle_use=iva_vehicle_use,
        regularized_year=regularized_year,
        counterparty_country=counterparty_country,
        counterparty_identification_state=_wire_token(counterparty_identification_state),
        recargo_amount=recargo_amount,
        irpf_category=irpf_category,
        usage_ratio_id=usage_ratio_id,
        prorrata_reference=prorrata_reference,
        art_104_tres_exclusion=_wire_token(art_104_tres_exclusion),
        input_classification=input_classification,
        prorrata_sector=prorrata_sector,
        purchase_invoice_evidence_id=purchase_invoice_evidence_id,
        attachment_ids=tuple(attachment_ids),
        notes=notes,
        actor=actor if (actor is not None and actor) else None,
        idempotency_key=idempotency_key,
        source_jurisdiction=source_jurisdiction,
        own_account_id=own_account_id,
        arrendamiento_ref=arrendamiento,
        inmueble_ref=inmueble,
        gasto_capital_inmobiliario=gasto_inmobiliario,
        posicion_ref=posicion,
        concepto_capital_mobiliario=concepto_capital_mobiliario,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerAddOperationResult,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=True,
    )
    projection = completed.projection
    handle_add_validation_refusal(completed, client.profile_id)

    transaction = projection.transaction
    if transaction is None or projection.review_status is None:
        raise invalid_completion_error(completed)
    require_add_success_correlation(
        completed,
        client.profile_id,
        transaction,
        booked_date,
        value_date,
        currency,
        amount,
        direction,
        description,
        counterparty,
        business_classification,
        input_classification,
        prorrata_sector,
        business_pct,
    )
    return projection


def _manual_classification_token(classification: BusinessClassification) -> ManualEntryClassificationToken:
    """Narrow a CLI classification to the tokens a person may assign by hand."""
    if classification is BusinessClassification.BUSINESS:
        return "BUSINESS"
    if classification is BusinessClassification.PERSONAL:
        return "PERSONAL"
    if classification is BusinessClassification.MIXED:
        return "MIXED"
    if classification is BusinessClassification.NOT_YET_PROCESSED:
        return "NOT_YET_PROCESSED"
    raise InternalInvariantError(f"ledger add received a pipeline-assigned classification: {classification.value}")


def _wire_token(value: object | None) -> str | None:
    """Render a CLI-owned token as its bounded wire spelling."""
    return None if value is None else str(value)


def _decimal_projection(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(value)
    except ArithmeticError:
        return None
    return parsed if parsed.is_finite() else None


__all__ = ["run_ledger_add"]


def invalid_add_refusal_receipt(
    completed: RegisteredOperationCompletion[LedgerAddOperationResult], profile_id: UUID
) -> bool:
    """Invalid add refusal receipt."""
    projection = completed.projection
    return (
        completed.terminal_condition is not OperationTerminalCondition.REFUSED
        or completed.refusal_code != LEDGER_ADD_VALIDATION_REFUSAL_CODE
        or completed.effect is not OperationEffect.NONE
        or (projection.profile_id != profile_id)
    )


def invalid_add_refusal_shape(projection: LedgerAddOperationResult) -> bool:
    """Invalid add refusal shape."""
    return bool(
        projection.transaction is not None
        or projection.bucket_event_ids
        or projection.validation_code is None
        or (not projection.validation_messages)
    )


def invalid_add_refusal_advisories(projection: LedgerAddOperationResult) -> bool:
    """Invalid add refusal advisories."""
    return (
        projection.advisory_input_classification is not None
        or projection.advisory_input_classification_inert
        or projection.advisory_sector_id is not None
        or projection.advisory_sector_unmatched
    )


def invalid_add_success_receipt(
    completed: RegisteredOperationCompletion[LedgerAddOperationResult],
    profile_id: UUID,
    expected_effect: OperationEffect,
) -> bool:
    """Invalid add success receipt."""
    projection = completed.projection
    return (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.refusal_code is not None
        or completed.effect is not expected_effect
        or (projection.profile_id != profile_id)
    )


def invalid_added_transaction_amount(
    transaction: LedgerTransactionProjection,
    expected_booked_date: str,
    expected_date: str,
    expected_amount: Decimal,
    expected_currency: str,
) -> bool:
    """Invalid added transaction amount."""
    return (
        transaction.booked_date != expected_booked_date
        or transaction.date != expected_date
        or _decimal_projection(transaction.amount) != expected_amount
        or (transaction.currency != expected_currency)
    )


def invalid_added_transaction_identity(
    transaction: LedgerTransactionProjection,
    direction: TransactionDirection,
    description: str,
    counterparty: str | None,
    business_classification: BusinessClassification,
) -> bool:
    """Invalid added transaction identity."""
    return (
        transaction.direction != direction.value
        or transaction.description != description.strip()
        or transaction.counterparty != (counterparty or "").strip()
        or (transaction.business_classification != business_classification.value)
    )


def invalid_add_success_advisories(
    projection: LedgerAddOperationResult, input_classification: str | None, prorrata_sector: str | None
) -> bool:
    """Invalid add success advisories."""
    return (
        projection.advisory_input_classification != input_classification
        or projection.advisory_sector_id != prorrata_sector
        or (projection.advisory_input_classification_inert and input_classification is None)
        or (projection.advisory_sector_unmatched and prorrata_sector is None)
    )


def invalid_added_business_fraction(
    business_pct: str | None, business_classification: BusinessClassification, transaction: LedgerTransactionProjection
) -> bool:
    """Invalid added business fraction."""
    return (
        business_pct is not None
        and business_classification is BusinessClassification.MIXED
        and (_decimal_projection(transaction.business_pct) != Decimal(business_pct.strip()))
    )
