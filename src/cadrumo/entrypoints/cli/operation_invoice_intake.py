"""Authenticated CLI bridges for invoice import and guided invoice intake."""

from __future__ import annotations

from pathlib import Path
from typing import Never
from uuid import UUID

import typer
from pydantic import BaseModel

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.commands.secure_input import read_protected_document_stdin
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.operation_access import OperationSecretInput
from cadrumo_client.transport.frontend_client import FrontendClient

from ...application.invoices.catalogue_intake_contracts import (
    INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID,
    INVOICE_WIZARD_OPERATION_DEFINITION_ID,
    InvoiceBookColumnRole,
    InvoiceImportProjection,
    InvoiceImportRequest,
    InvoiceImportStreamRequest,
    InvoiceWizardOutcome,
    InvoiceWizardProjection,
    InvoiceWizardRequest,
)
from ...application.invoices.catalogue_intake_refusal import (
    INVOICE_WIZARD_VALIDATION_REFUSAL_CODE,
)
from ...core.aggregation import IntracomOperationType
from ...core.field_role import FieldRole
from ...core.hashing import sha256_file
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.iva.schema import InvoiceKind, IvaCategory
from .ledger_support import ledger_invoice_validation_no_recovery

_STREAM_INPUT_REFUSAL_LOCALE_KEY = "cli.app.ledger.invoice.stream_input_refused"


def _submit[ProjectionT: BaseModel](
    request: BaseModel,
    *,
    client: FrontendClient,
    definition_id: str,
    result_type: type[ProjectionT],
    secret: OperationSecretInput | None = None,
) -> RegisteredOperationCompletion[ProjectionT]:
    """Submit one intake request through the invocation's immutable profile client."""
    if getattr(request, "profile_id", None) != client.profile_id:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return run_registered_operation(
        client,
        request,
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=result_type,
        request_version=1,
        result_version=1,
        timeout=120,
        allow_refusal_detail=True,
        secret=secret,
    )


def submit_invoice_import(
    ctx: typer.Context,
    *,
    source_path: Path,
    kind: InvoiceKind,
    country: str | None,
) -> InvoiceImportProjection:
    """Import one secure-reference invoice book and correlate its row effects."""
    try:
        absolute_path = source_path.resolve(strict=True)
        source_sha256 = sha256_file(absolute_path)
    except OSError as exc:
        error = InvoiceValidationError(
            "bulk invoice import file could not be read",
            translated_message="application.invoices.bulk_import.errors.file_read_failed",
            context={"path_name": source_path.name, "error_type": type(exc).__name__},
        )
        if (refusal := ledger_invoice_validation_no_recovery(error)) is not None:
            raise refusal from exc
        raise error from exc

    client = bound_profile_client(ctx)
    request = InvoiceImportRequest(
        profile_id=client.profile_id,
        kind=kind,
        source_path=str(absolute_path),
        source_sha256=source_sha256,
        country=country,
    )
    completed = _submit(
        request,
        client=client,
        definition_id=INVOICE_IMPORT_OPERATION_DEFINITION_ID,
        result_type=InvoiceImportProjection,
    )
    return _require_invoice_import_completion(completed, request)


def submit_invoice_import_stream(
    ctx: typer.Context,
    *,
    kind: InvoiceKind,
    country: str | None,
    apply: bool,
    source_sha256: str | None,
    column_roles: tuple[str, ...],
) -> InvoiceImportProjection:
    """Send workbook bytes only after the exact-profile operation admits its protected input."""
    client = bound_profile_client(ctx)
    if apply and source_sha256 is None:
        raise CliRefusedBoundaryError(translated_message="cli.app.ledger.invoice.stream_apply_digest_required")
    try:
        request = InvoiceImportStreamRequest(
            profile_id=client.profile_id,
            kind=kind,
            country=country,
            source_sha256=source_sha256,
            preview=not apply,
            column_roles=tuple(_stream_column_role(stated) for stated in column_roles),
        )
    except ValueError:
        raise CliRefusedBoundaryError(translated_message="cli.app.ledger.invoice.stream_metadata_refused") from None
    completed = _submit(
        request,
        client=client,
        definition_id=INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID,
        result_type=InvoiceImportProjection,
        secret=lambda: read_protected_document_stdin(refusal_message=_STREAM_INPUT_REFUSAL_LOCALE_KEY),
    )
    return _require_invoice_import_completion(completed, request)


def _stream_column_role(stated: str) -> InvoiceBookColumnRole:
    index, separator, role = stated.partition("=")
    if not separator or not index.isascii() or not index.isdecimal():
        raise ValueError("a workbook column role requires a zero-based column index and a role")
    return InvoiceBookColumnRole(column_index=int(index), role=FieldRole(role))


def _require_invoice_import_completion(
    completed: RegisteredOperationCompletion[InvoiceImportProjection],
    request: InvoiceImportRequest | InvoiceImportStreamRequest,
) -> InvoiceImportProjection:
    projection = completed.projection
    expected_effect = projection.settled_effect
    if (
        projection.profile_id != request.profile_id
        or projection.preview != request.preview
        or (request.source_sha256 is not None and projection.source_sha256 != request.source_sha256)
        or completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not expected_effect
        or completed.refusal_code is not None
    ):
        raise invalid_completion_error(completed)
    return projection


def submit_invoice_wizard(
    ctx: typer.Context,
    *,
    kind: InvoiceKind,
    counterparty_nif: str,
    counterparty_name: str,
    invoice_number: str,
    invoice_date: str,
    taxable_base: str,
    iva_rate: str | None,
    currency: str,
    country_code: str,
    operation_date: str | None,
    notes: str,
    iva_category: IvaCategory | None,
    operation_type: IntracomOperationType | None,
    retention_rate: str | None,
    retention_amount: str | None,
    invoice_class: str | None,
    series: str | None,
    rectifies_invoice_number: str | None,
    rectification_method: str | None,
    rectification_cause: str | None,
    rectification_direction: str | None,
    document_received_on: str | None,
    issuer_increase_election: str | None,
    issuer_minoracion_election: str | None,
    issuer_minoracion_regularisation_period: str | None,
    recipient_increase_period: str | None,
    exercised_deduction_period: str | None,
    art_80_tres_obligations_attested: bool | None,
    recargo_amount: str | None,
) -> InvoiceWizardProjection:
    """Validate and create one manually entered invoice in its bound worker."""
    client = bound_profile_client(ctx)
    request = InvoiceWizardRequest(
        profile_id=client.profile_id,
        kind=kind,
        counterparty_nif=counterparty_nif,
        counterparty_name=counterparty_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        currency=currency,
        country_code=country_code,
        operation_date=operation_date,
        notes=notes,
        iva_category=iva_category.value if iva_category is not None else None,
        operation_type=operation_type,
        retention_rate=retention_rate,
        retention_amount=retention_amount,
        invoice_class=invoice_class,
        series=series,
        rectifies_invoice_number=rectifies_invoice_number,
        rectification_method=rectification_method,
        rectification_cause=rectification_cause,
        rectification_direction=rectification_direction,
        document_received_on=document_received_on,
        issuer_increase_election=issuer_increase_election,
        issuer_minoracion_election=issuer_minoracion_election,
        issuer_minoracion_regularisation_period=issuer_minoracion_regularisation_period,
        recipient_increase_period=recipient_increase_period,
        exercised_deduction_period=exercised_deduction_period,
        art_80_tres_obligations_attested=art_80_tres_obligations_attested,
        recargo_amount=recargo_amount,
    )
    completed = _submit(
        request,
        client=client,
        definition_id=INVOICE_WIZARD_OPERATION_DEFINITION_ID,
        result_type=InvoiceWizardOutcome,
    )
    outcome = completed.projection
    if outcome.profile_id != client.profile_id:
        raise invalid_completion_error(completed)
    if outcome.outcome == "refused":
        _raise_invoice_wizard_refusal(completed, outcome, client.profile_id)

    return _invoice_wizard_success(completed, outcome, client.profile_id, kind)


__all__ = ["submit_invoice_import", "submit_invoice_import_stream", "submit_invoice_wizard"]


def _raise_invoice_wizard_refusal(
    completed: RegisteredOperationCompletion[InvoiceWizardOutcome], outcome: InvoiceWizardOutcome, profile_id: UUID
) -> Never:
    """Translate only a correlated prewrite wizard refusal and retain its receipt."""
    refusal = outcome.refusal
    if (
        refusal is None
        or outcome.result is not None
        or refusal.profile_id != profile_id
        or completed.terminal_condition is not OperationTerminalCondition.REFUSED
        or completed.effect is not OperationEffect.NONE
        or completed.refusal_code != INVOICE_WIZARD_VALIDATION_REFUSAL_CODE
    ):
        raise invalid_completion_error(completed)
    error = refusal.to_validation_error()
    rendered = ledger_invoice_validation_no_recovery(error)
    if rendered is None or rendered.context is None:
        raise invalid_completion_error(completed)
    rendered.context.update(
        {
            "operation_id": str(completed.operation_id),
            "terminal_condition": completed.terminal_condition.value,
            "effect": completed.effect.value,
            "refusal_code": completed.refusal_code,
        }
    )
    raise rendered


def _invoice_wizard_success(
    completed: RegisteredOperationCompletion[InvoiceWizardOutcome],
    outcome: InvoiceWizardOutcome,
    profile_id: UUID,
    kind: InvoiceKind,
) -> InvoiceWizardProjection:
    """Correlate the created or reused invoice and successful receipt."""
    projection = outcome.result
    if projection is None or outcome.refusal is not None:
        raise invalid_completion_error(completed)
    expected_effect = OperationEffect.NONE if projection.already_existed else OperationEffect.UPDATED
    if (
        _invoice_wizard_identity_invalid(projection, profile_id, kind)
        or completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.effect is not expected_effect
        or completed.refusal_code is not None
    ):
        raise invalid_completion_error(completed)
    return projection


def _invoice_wizard_identity_invalid(projection: InvoiceWizardProjection, profile_id: UUID, kind: InvoiceKind) -> bool:
    """Require exact invoice profile ownership and kind."""
    return (
        projection.profile_id != profile_id
        or projection.invoice.bucket_id is None
        or str(projection.invoice.bucket_id) != str(profile_id)
        or (projection.invoice.kind is not kind)
    )
