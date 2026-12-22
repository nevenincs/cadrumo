"""CLI bridge for worker-owned, exact-profile Modelo work inventory."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ...application.modelo.stale_filing_query import ModeloStaleFilingV1
from ...application.modelo.work_inventory_operation import (
    MODELO_WORK_LIST_OPERATION_DEFINITION_ID,
    ModeloWorkListProjection,
    ModeloWorkListRequest,
)
from ...core.bucket_pointer import resolve_active_bucket_id
from ...core.operations import OperationEffect, profile_operation_subject
from ...domain.modelos.work_unit import WorkUnit, WorkUnitState
from .common import common_no_active_profile_refusal


@dataclass(frozen=True, slots=True)
class ModeloWorkInventoryRead:
    """The profile's work units, and the finalized declarations their records moved under when asked for."""

    units: tuple[WorkUnit, ...]
    stale_filings: tuple[ModeloStaleFilingV1, ...]


def read_modelo_work_inventory(
    ctx: typer.Context, *, bucket_id: str | None, include_discarded: bool, include_stale_filings: bool = False
) -> ModeloWorkInventoryRead:
    """Return the admitted worker snapshot in canonical lifecycle order.

    ``include_stale_filings`` also asks which finalized declarations no longer
    match the records they were worked out from.
    """
    target = resolve_active_bucket_id()
    if target is None:
        raise common_no_active_profile_refusal()
    client = require_profile_client(ctx, expected_profile_id=UUID(target))
    if bucket_id is not None and bucket_id.strip() and bucket_id.strip() != str(client.profile_id):
        raise FrontendRefusedError(AccessDenialCode.PROFILE_MISMATCH.value)
    completed = run_registered_operation(
        client,
        ModeloWorkListRequest(
            profile_id=client.profile_id,
            include_discarded=include_discarded,
            include_stale_filings=include_stale_filings,
        ),
        definition_id=MODELO_WORK_LIST_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=ModeloWorkListProjection,
        request_version=1,
        result_version=1,
        timeout=60,
    )
    projection = completed.projection
    if (
        _work_inventory_receipt_invalid(completed, projection, client.profile_id, include_discarded)
        or (projection.stale_filings is not None) is not include_stale_filings
    ):
        raise invalid_completion_error(completed)
    return ModeloWorkInventoryRead(
        units=tuple(row.to_work_unit() for row in projection.units), stale_filings=projection.stale_filings or ()
    )


def _work_inventory_receipt_invalid(
    completed: RegisteredOperationCompletion[ModeloWorkListProjection],
    projection: ModeloWorkListProjection,
    profile_id: UUID,
    include_discarded: bool,
) -> bool:
    """Require the profile-owned read result and requested lifecycle population."""
    return (
        projection.profile_id != profile_id
        or projection.include_discarded is not include_discarded
        or completed.effect is not OperationEffect.NONE
        or any(row.bucket_id != str(profile_id) for row in projection.units)
        or (not include_discarded and any(row.state is not WorkUnitState.BORRADOR for row in projection.units))
    )
