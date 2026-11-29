"""CLI bridge for the exact-profile local AEAT sync status read."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion

from ...application.aeat_sync.status_operation import (
    LIVE_SYNC_STATUS_DEFINITION_ID,
    AeatSyncStatusRequest,
    AeatSyncStatusResultV1,
)
from ...core.bucket_pointer import require_active_bucket_id
from .operation_profile_operation import settled_profile_projection, submit_profile_operation


@dataclass(frozen=True, slots=True)
class SyncStatusRead:
    """Keep the settled receipt with the exact-profile sync status."""

    completion: RegisteredOperationCompletion[AeatSyncStatusResultV1]
    projection: AeatSyncStatusResultV1


def read_sync_status_for_cli(ctx: typer.Context) -> SyncStatusRead:
    """Read the exact-profile per-area sync standing from stored captures."""
    profile_id = UUID(require_active_bucket_id())
    client = require_profile_client(ctx, expected_profile_id=profile_id)
    completed = submit_profile_operation(
        client,
        profile_id,
        AeatSyncStatusRequest(profile_id=profile_id),
        definition_id=LIVE_SYNC_STATUS_DEFINITION_ID,
        result_type=AeatSyncStatusResultV1,
    )
    projection = settled_profile_projection(completed, AeatSyncStatusResultV1, profile_id, lambda _projection: None)
    return SyncStatusRead(completion=completed, projection=projection)


__all__ = ["SyncStatusRead", "read_sync_status_for_cli"]
