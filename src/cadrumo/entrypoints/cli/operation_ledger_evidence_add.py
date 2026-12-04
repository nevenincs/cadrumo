"""CLI transport bridge for registered purchase-invoice evidence addition."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import UUID

import typer

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.commands.secure_input import terminal_can_prompt_for_secrets

from ...application.ledger.actions_common import display_decimal
from ...application.ledger.evidence import MediaKind, derive_keyed_purchase_invoice_evidence_id, media_kind_for_path
from ...application.ledger.evidence_add_operation import (
    LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
    LedgerEvidenceAddProjection,
    LedgerEvidenceAddRequest,
    LedgerEvidenceAddStreamRequest,
)
from ...application.ledger.evidence_read_operation import LedgerEvidenceRecordProjection
from ...application.operations.secret_submission import EVIDENCE_DOCUMENT_MAX_BYTES, EVIDENCE_STREAM_DEFINITION_ID
from ...core.decimal.grammar import try_parse_canonical_decimal
from ...core.hex import is_hex16, is_hex64
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...domain.invoices.payload_normalisation import canonical_invoice_number

if TYPE_CHECKING:
    from io import BufferedIOBase


def run_ledger_evidence_add(
    ctx: typer.Context,
    *,
    source_path: str,
    supplier: str | None,
    invoice_number: str | None,
    invoice_date: str | None,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    notes: str,
    idempotency_key: str | None,
) -> LedgerEvidenceAddProjection:
    """Submit the exact-profile add and correlate its effect and full record."""
    client = bound_profile_client(ctx)
    request = LedgerEvidenceAddRequest(
        profile_id=client.profile_id,
        source_path=source_path,
        source_directory=str(Path.cwd()),
        supplier=supplier,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        taxable_base=None if taxable_base is None else display_decimal(taxable_base),
        iva_rate=None if iva_rate is None else display_decimal(iva_rate),
        iva_amount=None if iva_amount is None else display_decimal(iva_amount),
        notes=notes,
        idempotency_key=idempotency_key,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerEvidenceAddProjection,
        request_version=1,
        result_version=1,
        timeout=120,
    )
    return _require_evidence_add_completion(completed, request)


def run_ledger_evidence_add_stream(
    ctx: typer.Context,
    *,
    source_path: str,
    supplier: str | None,
    invoice_number: str | None,
    invoice_date: str | None,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    notes: str,
    idempotency_key: str | None,
) -> LedgerEvidenceAddProjection:
    """Submit one protected document from stdin to the exact authenticated profile."""
    client = bound_profile_client(ctx)
    request = LedgerEvidenceAddStreamRequest(
        profile_id=client.profile_id,
        source_path=source_path,
        supplier=supplier,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        taxable_base=None if taxable_base is None else display_decimal(taxable_base),
        iva_rate=None if iva_rate is None else display_decimal(iva_rate),
        iva_amount=None if iva_amount is None else display_decimal(iva_amount),
        notes=notes,
        idempotency_key=idempotency_key,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=EVIDENCE_STREAM_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerEvidenceAddProjection,
        request_version=1,
        result_version=1,
        timeout=120,
        secret=_read_document_stdin(),
    )
    return _require_evidence_add_completion(completed, request)


def _require_evidence_add_completion(
    completed: RegisteredOperationCompletion[LedgerEvidenceAddProjection],
    request: LedgerEvidenceAddRequest | LedgerEvidenceAddStreamRequest,
) -> LedgerEvidenceAddProjection:
    projection = completed.projection
    expected_media_kind = media_kind_for_path(request.source_path) or MediaKind.PDF
    # No event: a keyed replay, or the evidence already held for this document and invoice number.
    replay = not projection.bucket_event_ids
    record = projection.record
    invalid = (
        invalid_evidence_add_receipt(completed, projection, record, request.profile_id, expected_media_kind)
        or invalid_evidence_add_events(projection, record, replay, request.source_path)
        or invalid_evidence_add_fields(
            record,
            request.supplier,
            request.invoice_number,
            request.invoice_date,
            None if request.taxable_base is None else Decimal(request.taxable_base),
            None if request.iva_rate is None else Decimal(request.iva_rate),
            None if request.iva_amount is None else Decimal(request.iva_amount),
            request.notes,
        )
        or invalid_evidence_add_identity(record, request.profile_id, request.idempotency_key, replay=replay)
    )
    if invalid:
        raise invalid_completion_error(completed)
    return projection


def _read_document_stdin() -> bytearray:
    """Read one bounded binary document from redirected stdin into a wipeable buffer."""
    refusal = "cli.app.ledger.evidence.stream_input_refused"
    if terminal_can_prompt_for_secrets():
        raise CliRefusedBoundaryError(translated_message=refusal)
    data = bytearray(EVIDENCE_DOCUMENT_MAX_BYTES + 1)
    try:
        size = cast("BufferedIOBase", sys.stdin.buffer).readinto(data)
        if size is None or not 0 < size <= EVIDENCE_DOCUMENT_MAX_BYTES:
            raise CliRefusedBoundaryError(translated_message=refusal)
        del data[size:]
        return data
    except (AttributeError, OSError, ValueError):
        data[:] = bytes(len(data))
        raise CliRefusedBoundaryError(translated_message=refusal) from None
    except BaseException:
        data[:] = bytes(len(data))
        raise


def _decimal_matches(projected: str | None, expected: Decimal | None) -> bool:
    if projected is None or expected is None:
        return projected is None and expected is None
    parsed = try_parse_canonical_decimal(projected, signed=False)
    return parsed is not None and display_decimal(parsed) == display_decimal(expected)


def _invoice_number_matches(projected: str | None, expected: str | None) -> bool:
    if projected is None or expected is None:
        return projected is None and expected is None
    return canonical_invoice_number(projected) == canonical_invoice_number(expected)


def _keyed_id(profile_id: UUID, idempotency_key: str) -> str:
    return derive_keyed_purchase_invoice_evidence_id(
        bucket_id=str(profile_id),
        idempotency_key=idempotency_key,
    )


__all__ = ["run_ledger_evidence_add", "run_ledger_evidence_add_stream"]


def invalid_evidence_add_receipt(
    completed: RegisteredOperationCompletion[LedgerEvidenceAddProjection],
    projection: LedgerEvidenceAddProjection,
    record: LedgerEvidenceRecordProjection,
    profile_id: UUID,
    expected_media_kind: MediaKind,
) -> bool:
    """Correlate the successful write receipt, profile, and source media kind."""
    return (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.refusal_code is not None
        or completed.effect is not OperationEffect.UPDATED
        or (projection.profile_id != profile_id)
        or (record.bucket_id != str(profile_id))
        or (record.media_kind is not expected_media_kind)
    )


def invalid_evidence_add_events(
    projection: LedgerEvidenceAddProjection,
    record: LedgerEvidenceRecordProjection,
    replay: bool,
    source_path: str,
) -> bool:
    """Check event cardinality (at most one), source digest, and the path of a newly written record."""
    return (
        len(projection.bucket_event_ids) > 1
        or any(not is_hex64(event_id) for event_id in projection.bucket_event_ids)
        or (record.attachment_id != record.source_sha256)
        or (not replay and record.source_path != source_path)
    )


def invalid_evidence_add_fields(
    record: LedgerEvidenceRecordProjection,
    supplier: str | None,
    invoice_number: str | None,
    invoice_date: str | None,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    notes: str,
) -> bool:
    """Compare the returned invoice fields to the submitted caller values."""
    return (
        record.supplier != supplier
        or (not _invoice_number_matches(record.invoice_number, invoice_number))
        or record.invoice_date != invoice_date
        or (not _decimal_matches(record.taxable_base, taxable_base))
        or (not _decimal_matches(record.iva_rate, iva_rate))
        or (not _decimal_matches(record.iva_amount, iva_amount))
        or (record.notes != notes)
    )


def invalid_evidence_add_identity(
    record: LedgerEvidenceRecordProjection, profile_id: UUID, idempotency_key: str | None, *, replay: bool
) -> bool:
    """Require a new record's keyed identity, and every identifier's exact shape.

    Evidence already held keeps the identifier it was stored under, whatever key the re-add brought.
    """
    return (
        idempotency_key is not None and not replay and record.evidence_id != _keyed_id(profile_id, idempotency_key)
    ) or not is_hex16(record.evidence_id)
