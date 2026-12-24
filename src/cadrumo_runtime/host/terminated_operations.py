"""Parent settlement for an already contained native profile worker."""

from __future__ import annotations

import time
from pathlib import Path

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.application.operations.models import OperationId
from cadrumo.application.operations.persistence.journal import OperationRecoveryInventoryDisposition
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.terminated_owner import settle_terminated_operation
from cadrumo.core.logging import get_logger
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

_LOGGER = get_logger(__name__)


async def settle_terminated_worker_operations(
    *, root: Path, identity: ProfileWorkerIdentity, registry: OperationRegistry, deadline: float
) -> None:
    """Scan credential-free records only after native containment is confirmed.

    A record this build cannot read is never written: it is logged and passed
    over, and its lease, if the dead worker held it, keeps its subject until
    whoever can read the record settles it. An expired matching lease stays
    with ordinary reconciliation. The caller retains this
    attempt until completion; a timed-out thread is never termination evidence.
    """
    journal = OperationJournalRepository(storage_root=root)
    leases = OperationLeaseFilesystemRepository(storage_root=root)
    cursor = None
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("terminated worker settlement budget exhausted")
        page = await journal.inventory_page(after=cursor, limit=128)
        for entry in page.entries:
            if time.monotonic() >= deadline:
                raise TimeoutError("terminated worker settlement budget exhausted")
            if entry.disposition is OperationRecoveryInventoryDisposition.REFUSED:
                _LOGGER.warning("terminated worker operation left unsettled operation=%s", entry.operation_id)
                continue
            await settle_terminated_operation(
                operation_id=entry.operation_id,
                terminated_owner_id=identity.operation_owner_id,
                journal=journal,
                leases=leases,
                registry=registry,
                observed_at=now(),
            )
        if not page.has_more:
            return
        cursor = page.next_cursor


async def settle_drained_worker_operations(
    *,
    root: Path,
    identity: ProfileWorkerIdentity,
    registry: OperationRegistry,
    operation_ids: tuple[OperationId, ...],
    deadline: float,
) -> None:
    """Settle the work a drained worker reported unfinished, once its containment is confirmed.

    The worker's own drain receipt names these operations, so no journal scan
    is needed. Each keeps its last effect: work whose executor was entered
    ends with an unknown effect. A record another owner leases is untouched.
    """
    journal = OperationJournalRepository(storage_root=root)
    leases = OperationLeaseFilesystemRepository(storage_root=root)
    for operation_id in operation_ids:
        if time.monotonic() >= deadline:
            raise TimeoutError("drained worker settlement budget exhausted")
        await settle_terminated_operation(
            operation_id=operation_id,
            terminated_owner_id=identity.operation_owner_id,
            journal=journal,
            leases=leases,
            registry=registry,
            observed_at=now(),
        )
