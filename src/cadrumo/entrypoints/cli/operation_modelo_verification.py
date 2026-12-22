"""Bounded CLI client for registered modelo revision, verification and filing."""

from __future__ import annotations

from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.frontend_client import FrontendClient
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ...application.modelo.operation_shared import (
    MODELO_WORK_FILE_OPERATION_DEFINITION_ID,
    MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
)
from ...application.modelo.revision_selection_operation import (
    MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
    ModeloWorkRevisionProjection,
    ModeloWorkRevisionRequest,
)
from ...application.modelo.selectors import ModeloCalculationRevisionDefault, ModeloCalculationRevisionSelector
from ...application.modelo.work_address_errors import ModeloWorkAddressNotFoundError
from ...application.modelo.work_filing_contracts import ModeloWorkFilePublicResultV2, ModeloWorkFileRequest
from ...application.modelo.work_verification_contracts import ModeloWorkVerifyPublicResultV2, ModeloWorkVerifyRequest
from ...application.operations.public_period import PublicPeriod
from ...core.bucket_pointer import resolve_active_bucket_id
from ...core.operations import (
    EFFECTS_OF_A_SUCCEEDED_RECEIPT,
    OperationEffect,
    profile_operation_subject,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from .common import common_no_active_profile_refusal
from .modelo_behavior_support import work_address_for_cli
from .modelo_cli_support import selector_bad_parameter, validate_calculation_revision_id
from .state_projection_support import authority_operation

#: Annual verification checks the stored quarterly chain and workflow gates.
#: Like calculation, it can outlast a transport exchange without being stuck.
_VERIFICATION_SETTLEMENT_SECONDS = 1800.0

#: Filing checks the reviewed revision and commits its local record.
#: Keep its settlement horizon separate from each bounded transport exchange.
_FILING_SETTLEMENT_SECONDS = 1800.0


def read_modelo_work_revision(
    client: FrontendClient, request: ModeloWorkRevisionRequest, *, timeout: float = 60
) -> RegisteredOperationCompletion[ModeloWorkRevisionProjection]:
    """Select a revision through the exact-profile registered read."""
    if request.profile_id != client.profile_id:
        raise RefusalError(RefusalCode.INVALID_FRAME)
    completed = run_registered_operation(
        client,
        request,
        definition_id=MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=ModeloWorkRevisionProjection,
        request_version=1,
        result_version=1,
        timeout=timeout,
    )
    projection = completed.projection
    if (
        not isinstance(projection, ModeloWorkRevisionProjection)
        or projection.profile_id != client.profile_id
        or projection.unit.bucket_id != str(client.profile_id)
        or completed.effect is not OperationEffect.NONE
    ):
        raise invalid_completion_error(completed)
    return completed


def select_modelo_work_revision_for_cli(
    ctx: typer.Context,
    *,
    calculation_revision_id: str | None,
    work_unit_id: str | None,
    modelo: str | None,
    year: int | None,
    period: str | None,
    revision: str | None,
    bucket_id: str | None,
    selector: ModeloCalculationRevisionSelector,
    default_for: ModeloCalculationRevisionDefault | None,
    timeout: float = 60,
) -> tuple[FrontendClient, ModeloWorkRevisionProjection]:
    """Resolve an operator revision address only inside its admitted profile."""
    target = resolve_active_bucket_id()
    if target is None:
        raise common_no_active_profile_refusal()
    client = require_profile_client(ctx, expected_profile_id=UUID(target))
    if bucket_id is not None and bucket_id.strip() and bucket_id.strip() != str(client.profile_id):
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
    validated_id = (
        validate_calculation_revision_id(calculation_revision_id) if calculation_revision_id is not None else None
    )
    request = _work_revision_request(
        client.profile_id,
        validated_id,
        work_unit_id,
        modelo,
        year,
        period,
        revision,
        bucket_id,
        selector,
        default_for,
        operation=authority_operation(ctx),
    )
    completed = read_modelo_work_revision(client, request, timeout=timeout)
    projection = completed.projection
    if not isinstance(projection, ModeloWorkRevisionProjection):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return client, projection


def run_modelo_work_verification(
    client: FrontendClient,
    *,
    work_unit_id: str,
    request: ModeloWorkVerifyRequest,
    timeout: float = 60,
    settlement_timeout: float = _VERIFICATION_SETTLEMENT_SECONDS,
) -> RegisteredOperationCompletion[ModeloWorkVerifyPublicResultV2]:
    """Submit one selected exact revision to the canonical verify executor."""
    completed = run_registered_operation(
        client,
        request,
        definition_id=MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
        subject_ref=work_unit_id,
        result_type=ModeloWorkVerifyPublicResultV2,
        request_version=1,
        result_version=2,
        timeout=timeout,
        settlement_timeout=settlement_timeout,
    )
    projection = completed.projection
    if (
        not isinstance(projection, ModeloWorkVerifyPublicResultV2)
        or projection.calculation_revision_id != request.calculation_revision_id
        or projection.advisories.work_unit_id != work_unit_id
        or projection.advisories.calculation_revision_id != request.calculation_revision_id
        or completed.effect not in EFFECTS_OF_A_SUCCEEDED_RECEIPT
    ):
        raise invalid_completion_error(completed)
    return completed


def run_modelo_work_filing(
    client: FrontendClient,
    *,
    work_unit_id: str,
    request: ModeloWorkFileRequest,
    timeout: float = 60,
    settlement_timeout: float = _FILING_SETTLEMENT_SECONDS,
) -> RegisteredOperationCompletion[ModeloWorkFilePublicResultV2]:
    """Submit one exact reviewed revision for local filing only."""
    completed = run_registered_operation(
        client,
        request,
        definition_id=MODELO_WORK_FILE_OPERATION_DEFINITION_ID,
        subject_ref=work_unit_id,
        result_type=ModeloWorkFilePublicResultV2,
        request_version=2,
        result_version=2,
        timeout=timeout,
        settlement_timeout=settlement_timeout,
    )
    projection = completed.projection
    if (
        not isinstance(projection, ModeloWorkFilePublicResultV2)
        or projection.work_unit_id != work_unit_id
        or projection.record.bucket_id != str(client.profile_id)
        or projection.calculation_revision_id != request.approval.calculation_revision_id
        or projection.advisories.work_unit_id != work_unit_id
        or projection.advisories.calculation_revision_id != request.approval.calculation_revision_id
        or not projection.handoff_required
        or completed.effect not in EFFECTS_OF_A_SUCCEEDED_RECEIPT
    ):
        raise invalid_completion_error(completed)
    return completed


__all__ = [
    "read_modelo_work_revision",
    "run_modelo_work_filing",
    "run_modelo_work_verification",
    "select_modelo_work_revision_for_cli",
]


def _work_revision_request(
    profile_id: UUID,
    validated_id: str | None,
    work_unit_id: str | None,
    modelo: str | None,
    year: int | None,
    period: str | None,
    revision: str | None,
    bucket_id: str | None,
    selector: ModeloCalculationRevisionSelector,
    default_for: ModeloCalculationRevisionDefault | None,
    *,
    operation: PinnedAuthorityOperation,
) -> ModeloWorkRevisionRequest:
    """Resolve the same complete work address before constructing its registered selection."""
    has_work_address = any(value is not None for value in (work_unit_id, modelo, year, period, revision))
    if has_work_address or validated_id is None:
        try:
            address = work_address_for_cli(
                work_unit_id=work_unit_id,
                modelo=modelo,
                year=year,
                period=period,
                revision=revision,
                bucket_id=bucket_id,
                operation=operation,
            )
        except ModeloWorkAddressNotFoundError as error:
            raise selector_bad_parameter(error) from error
        selected_work_unit_id = address.work_unit_id or address.operator_work_unit_id
        selected_modelo = address.modelo
        selected_year = address.filing_year
        selected_period = address.period
        selected_revision = address.registry_revision_id
    else:
        selected_work_unit_id = selected_modelo = selected_year = selected_period = selected_revision = None
    request = ModeloWorkRevisionRequest(
        profile_id=profile_id,
        calculation_revision_id=validated_id,
        work_unit_id=selected_work_unit_id,
        modelo=selected_modelo,
        year=selected_year,
        period=PublicPeriod.from_period(selected_period) if selected_period is not None else None,
        revision=selected_revision,
        selector=selector,
        default_for=default_for,
    )
    return request
