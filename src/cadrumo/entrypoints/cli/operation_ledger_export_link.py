"""Authenticated CLI bridges for the canonical ledger export and link actions."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.export.tabular import ExportSerializationFormat
from ...application.ledger.export_operation import (
    LEDGER_EXPORT_OPERATION_DEFINITION_ID,
    LedgerExportProjection,
    LedgerExportRequest,
)
from ...application.ledger.link_operation import (
    LEDGER_LINK_OPERATION_DEFINITION_ID,
    LEDGER_LINK_VALIDATION_REFUSAL_CODE,
    LedgerLinkOperationResult,
    LedgerLinkProjection,
    LedgerLinkRequest,
)
from ...application.operations.public_period import PublicPeriod
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language as active_output_language
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period


def export_ledger_for_cli(
    ctx: typer.Context,
    *,
    output: Path,
    export_format: ExportSerializationFormat,
    include_inactive: bool,
    period: Period | None,
    every_period: bool,
    actor: str | None,
) -> LedgerExportProjection:
    """Publish one export through the immutable profile client and correlate its report."""
    client = bound_profile_client(ctx)
    output_path = str(output.absolute())
    public_period = PublicPeriod.from_period(period) if period is not None else None
    request = LedgerExportRequest(
        profile_id=client.profile_id,
        output_path=output_path,
        export_format=export_format,
        include_inactive=include_inactive,
        period=public_period,
        every_period=every_period,
        actor=actor or str(client.profile_id),
        output_language=OutputLanguage(active_output_language()),
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_EXPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerExportProjection,
        request_version=1,
        result_version=1,
        timeout=120,
    )
    projection = completed.projection
    _require_ledger_export_result(completed, projection, client.profile_id, output_path, export_format)
    return projection


def link_ledger_invoice_for_cli(
    ctx: typer.Context,
    *,
    transaction_id: str,
    invoice_id: str,
    actor: str | None,
) -> LedgerLinkOperationResult:
    """Resolve and atomically link an invoice in the exact profile worker."""
    client = bound_profile_client(ctx)
    actor_label = (actor or "operator").strip() or "operator"
    request = LedgerLinkRequest(
        profile_id=client.profile_id,
        output_language=OutputLanguage(active_output_language()),
        transaction_id=transaction_id,
        invoice_id=invoice_id,
        actor=actor_label,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_LINK_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerLinkOperationResult,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=True,
    )
    result = completed.projection
    if (
        result.profile_id != client.profile_id
        or result.transaction_id != transaction_id
        or _link_invoice_selector_invalid(result, invoice_id)
    ):
        raise invalid_completion_error(completed)

    if result.outcome == "refused":
        _require_ledger_link_refusal(completed, result)
        return result

    projection = result.projection
    _require_ledger_link_success(
        completed, projection, client.profile_id, transaction_id, result.invoice_id, actor_label
    )
    return result


__all__ = ["export_ledger_for_cli", "link_ledger_invoice_for_cli"]


def _ledger_export_terminal_invalid(completed: RegisteredOperationCompletion[LedgerExportProjection]) -> bool:
    """Require a successful updated export receipt without refusal."""
    return (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.UPDATED
        or completed.refusal_code is not None
    )


def _require_ledger_export_result(
    completed: RegisteredOperationCompletion[LedgerExportProjection],
    projection: LedgerExportProjection,
    profile_id: UUID,
    output_path: str,
    export_format: ExportSerializationFormat,
) -> None:
    """Correlate published export identity, row ownership, and one event."""
    if (
        _ledger_export_terminal_invalid(completed)
        or projection.profile_id != profile_id
        or projection.bucket_id != str(profile_id)
        or projection.output_path != output_path
        or (projection.export_format is not export_format)
        or (projection.row_count != len(projection.rows))
        or (len(projection.bucket_event_ids) != 1)
        or any(row.bucket_id != str(profile_id) for row in projection.rows)
    ):
        raise invalid_completion_error(completed)


def _require_ledger_link_refusal(
    completed: RegisteredOperationCompletion[LedgerLinkOperationResult], result: LedgerLinkOperationResult
) -> None:
    """Correlate a closed invoice-link refusal with an unchanged receipt."""
    if (
        completed.terminal_condition is not OperationTerminalCondition.REFUSED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code != LEDGER_LINK_VALIDATION_REFUSAL_CODE
        or (
            result.reason
            not in {"missing_invoice", "ambiguous_invoice", "cross_bucket_invoice", "transaction_takes_no_invoice"}
        )
        or any(not candidate.startswith(result.invoice_id) for candidate in result.candidate_invoice_ids)
        or (result.projection is not None)
    ):
        raise invalid_completion_error(completed)


def _link_invoice_selector_invalid(result: LedgerLinkOperationResult, selector: str) -> bool:
    """Require the result to name the selector, or the one invoice that selector resolved to."""
    if result.outcome == "refused":
        return result.invoice_id != selector
    return not result.invoice_id.startswith(selector)


def _ledger_link_terminal_invalid(completed: RegisteredOperationCompletion[LedgerLinkOperationResult]) -> bool:
    """Require the successful updated linkage receipt without refusal."""
    return (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.UPDATED
        or completed.refusal_code is not None
    )


def _ledger_link_transaction_invalid(projection: LedgerLinkProjection, invoice_id: str) -> bool:
    """Correlate the linked transaction, invoice, and single mutation event."""
    return (
        projection.transaction.transaction_id != projection.transaction_id
        or projection.transaction.invoice_id != invoice_id
        or len(projection.bucket_event_ids) != 1
    )


def _require_ledger_link_success(
    completed: RegisteredOperationCompletion[LedgerLinkOperationResult],
    projection: LedgerLinkProjection | None,
    profile_id: UUID,
    transaction_id: str,
    invoice_id: str,
    actor_label: str,
) -> None:
    """Correlate exact linkage coordinates before exposing successful mutation."""
    if (
        _ledger_link_terminal_invalid(completed)
        or projection is None
        or projection.profile_id != profile_id
        or projection.bucket_id != str(profile_id)
        or (projection.invoice_id != invoice_id)
        or (projection.actor != actor_label)
        or (not projection.transaction_id.startswith(transaction_id.strip().lower()))
        or _ledger_link_transaction_invalid(projection, invoice_id)
    ):
        raise invalid_completion_error(completed)
