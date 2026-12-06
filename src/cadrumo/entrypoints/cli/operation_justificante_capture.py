"""CLI bridge for exact-profile live justificante capture."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_deadlines import provider_login_settlement_seconds
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.calculations.observations_repository import ObservationSourceKind
from ...application.live.justificante_capture_operation import (
    JUSTIFICANTE_CAPTURE_DEFINITION_ID,
    JUSTIFICANTE_IMPORT_DEFINITION_ID,
    JustificanteCapturePublicResultV1,
    JustificanteCaptureRequest,
    JustificanteImportPublicResultV1,
    JustificanteImportRequest,
)
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period


@dataclass(frozen=True, slots=True)
class JustificanteCaptureRead:
    """Keep the settled runtime receipt with the restored capture projection."""

    completion: RegisteredOperationCompletion[JustificanteCapturePublicResultV1]
    projection: JustificanteCapturePublicResultV1


def capture_justificante_for_cli(
    ctx: typer.Context,
    *,
    profile_id: UUID,
    modelo: str,
    year: int,
    period: Period,
) -> JustificanteCaptureRead:
    """Submit one receipt capture through the profile-bound operation worker."""
    if period.filing_year != year:
        raise typer.BadParameter("justificante capture period year does not match the requested year")

    client = require_profile_client(ctx, expected_profile_id=profile_id)
    request = JustificanteCaptureRequest(
        profile_id=profile_id,
        modelo=modelo,
        year=year,
        period=period.registry_token,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=JUSTIFICANTE_CAPTURE_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        result_type=JustificanteCapturePublicResultV1,
        request_version=1,
        result_version=1,
        timeout=120,
        settlement_timeout=provider_login_settlement_seconds(after_login=120),
    )
    projection = _require_receipt_completion(completed, request, JustificanteCapturePublicResultV1)
    return JustificanteCaptureRead(completion=completed, projection=projection)


def import_justificante_for_cli(
    ctx: typer.Context,
    *,
    profile_id: UUID,
    modelo: str,
    period: Period,
    source_path: str,
    expected_csv: str,
) -> JustificanteImportPublicResultV1:
    """Submit metadata and the expected code on the worker's separate channels."""
    client = require_profile_client(ctx, expected_profile_id=profile_id)
    request = JustificanteImportRequest(
        profile_id=profile_id,
        modelo=modelo,
        year=period.filing_year,
        period=period.registry_token,
        source_path=source_path,
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=JUSTIFICANTE_IMPORT_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        result_type=JustificanteImportPublicResultV1,
        request_version=1,
        result_version=1,
        timeout=120,
        secret=bytearray(expected_csv, "ascii"),
    )
    return _require_receipt_completion(completed, request, JustificanteImportPublicResultV1)


__all__ = ["JustificanteCaptureRead", "capture_justificante_for_cli", "import_justificante_for_cli"]


def _require_receipt_completion[ResultT: JustificanteImportPublicResultV1](
    completed: RegisteredOperationCompletion[ResultT],
    request: JustificanteCaptureRequest,
    result_type: type[ResultT],
) -> ResultT:
    """Correlate persisted evidence with the submitted scope and settled write."""
    projection = completed.projection
    is_import = isinstance(request, JustificanteImportRequest)
    expected_source = (
        ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE if is_import else ObservationSourceKind.AEAT_SEDE_LIVE_CAPTURE
    )
    if (
        type(projection) is not result_type
        or str(projection.bucket_id) != str(request.profile_id)
        or str(projection.modelo) != request.modelo
        or projection.filing_year != request.year
        or str(projection.period) != request.period
        or projection.source_kind is not expected_source
        or (is_import and projection.expediente_id is not None)
    ):
        raise invalid_completion_error(completed)
    if (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.refusal_code is not None
        or completed.effect is not OperationEffect.UPDATED
        or projection.calendar_evidence_available != projection.justificante_metadata_registered
        or projection.modelo_filing_record_required != (not projection.filing_evidence_stamped)
        or projection.filing_evidence_stamped != (projection.filing_record_id is not None)
    ):
        raise invalid_completion_error(completed)
    return projection
