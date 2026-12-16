"""CLI transport bridge for worker-owned ledger transaction allocation."""

from __future__ import annotations

from decimal import Decimal
from typing import Never
from uuid import UUID

import typer

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.ledger.actions_common import display_decimal
from ...application.ledger.allocate_operation import (
    LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
    LedgerAllocateOperationResult,
    LedgerAllocateRequest,
)
from ...application.ledger.rule_results import LEDGER_RULE_VALIDATION_REFUSAL_CODE
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language as active_output_language
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from .ledger_allocate_correlation import correlate_ledger_allocation


def run_ledger_allocate(
    ctx: typer.Context,
    *,
    transaction_id: str,
    business_pct: Decimal,
    category_id: str | None,
    usage_ratio_id: str | None,
    prorrata_reference: str | None,
    actor: str | None,
) -> LedgerAllocateOperationResult:
    """Run one exact-profile allocation and correlate its typed result and effect."""
    client = bound_profile_client(ctx)
    request = LedgerAllocateRequest(
        profile_id=client.profile_id,
        output_language=OutputLanguage(active_output_language()),
        transaction_id=transaction_id,
        business_pct=display_decimal(business_pct),
        category_id=category_id,
        usage_ratio_id=usage_ratio_id,
        prorrata_reference=prorrata_reference,
        actor=actor if (actor is not None and actor) else None,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_ALLOCATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerAllocateOperationResult,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=True,
    )
    projection = completed.projection
    if projection.outcome == "validation_error":
        _raise_category_refusal(completed, client.profile_id, category_id)
    correlate_ledger_allocation(
        completed, client.profile_id, business_pct, transaction_id, category_id, usage_ratio_id, prorrata_reference
    )
    return projection


def _raise_category_refusal(
    completed: RegisteredOperationCompletion[LedgerAllocateOperationResult],
    profile_id: UUID,
    category_id: str | None,
) -> Never:
    """Render the operation's category refusal, after checking it is the no-effect refusal it claims."""
    projection = completed.projection
    if (
        completed.terminal_condition is not OperationTerminalCondition.REFUSED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code != LEDGER_RULE_VALIDATION_REFUSAL_CODE
        or projection.profile_id != profile_id
        or projection.validation_code != "category"
    ):
        raise invalid_completion_error(completed)
    raise CliRefusedBoundaryError(
        translated_message="cli.ledger.errors.unknown_category",
        context={
            "operation_id": str(completed.operation_id),
            "terminal_condition": completed.terminal_condition.value,
            "effect": completed.effect.value,
            "refusal_code": completed.refusal_code or "",
            "category": category_id or "",
            "example": projection.category_example or "",
        },
    )
