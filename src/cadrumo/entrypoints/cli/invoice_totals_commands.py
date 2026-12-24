"""``aeat app ledger invoice totals``: what the invoices of one kind issued between two dates add up to."""

from __future__ import annotations

from datetime import date
from uuid import UUID

import typer
from pydantic import ValidationError

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.invoices.totals_operation import (
    LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
    LedgerInvoiceTotalsRequest,
    LedgerInvoiceTotalsResult,
)
from ...application.operations.public_scalar import PublicDecimal
from ...core.bucket_pointer import require_active_bucket_id
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language, tr
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.iva.schema import InvoiceKind
from .common import emit_envelope
from .date_parsing import parse_iso_date
from .ledger_results import LedgerInvoiceTotalsEnvelope


def _request(profile_id: UUID, kind: InvoiceKind, first: date, last: date) -> LedgerInvoiceTotalsRequest:
    try:
        return LedgerInvoiceTotalsRequest(
            profile_id=profile_id,
            kind=kind,
            issued_from=first,
            issued_to=last,
            output_language=OutputLanguage(output_language()),
        )
    except ValidationError as exc:
        raise InvoiceValidationError(tr("cli.app.ledger.invoice.totals_invalid")) from exc


def invoice_totals(ctx: typer.Context, kind: InvoiceKind, issued_from: str, issued_to: str) -> None:
    """Add up the invoices of one kind issued between two dates."""
    first, last = parse_iso_date(issued_from, label="--from"), parse_iso_date(issued_to, label="--to")
    client = require_profile_client(ctx, expected_profile_id=UUID(require_active_bucket_id()))
    completed = run_registered_operation(
        client,
        _request(client.profile_id, kind, first, last),
        definition_id=LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerInvoiceTotalsResult,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=False,
    )
    if (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code is not None
        or completed.projection.profile_id != client.profile_id
    ):
        raise invalid_completion_error(completed)
    answer = completed.projection
    fields = {
        name: value.decimal if isinstance(value, PublicDecimal) else value
        for name, value in answer
        if name != "profile_id"
    }
    emit_envelope(
        ctx,
        command="ledger.invoice.totals",
        result=LedgerInvoiceTotalsEnvelope.model_validate(
            fields
            | {
                "kind": answer.kind.value,
                "issued_from": answer.issued_from.isoformat(),
                "issued_to": answer.issued_to.isoformat(),
                "currencies": list(answer.currencies),
                "words_language": answer.words_language.value,
            }
        ),
        lines=(
            f"{answer.total_eur.decimal} EUR\t{answer.included_count}/{answer.count}",
            answer.left_out,
            answer.accrual_note,
            answer.basis_note,
        ),
    )


__all__ = ["invoice_totals"]
