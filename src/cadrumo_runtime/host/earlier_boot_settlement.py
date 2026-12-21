"""Runtime-owned release of the operation leases an earlier boot of this storage root left held."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.application.operations.terminated_owner import settle_earlier_boot_lease
from cadrumo.core.diagnostic_log import diagnostic_error_fields, diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo.core.time.clock import now

_LOGGER = get_logger(__name__)

EARLIER_BOOT_SETTLEMENT_SECONDS = 10.0
"""The longest startup waits on this pass; what is left is settled by ordinary lapse reconciliation."""


def settle_earlier_boot_operations(root: Path) -> int | None:
    """Release every operation lease an earlier boot left held under ``root``, without raising.

    Call only once this runtime owns the root's endpoint and before it admits
    any connection. An earlier boot's workers ended with its runtime, so a
    lease held now has a dead owner. Without this pass that owner's
    unfinished operation held its subject until its lease expired, and its
    lease names no instant a person could wait for. Each lease is settled on
    its own: an unreadable record is logged by operation and left to ordinary
    reconciliation. Returns how many leases were released, or ``None`` when
    the pass could not list them.
    """
    try:
        released = asyncio.run(_settle(root, deadline=time.monotonic() + EARLIER_BOOT_SETTLEMENT_SECONDS))
    except Exception as error:
        diagnostic_event(
            _LOGGER,
            "earlier_boot_operations_unsettled",
            fields=diagnostic_error_fields(error),
            level=logging.WARNING,
        )
        return None
    diagnostic_event(_LOGGER, "earlier_boot_operations_settled", fields={"item_count": released}, level=logging.INFO)
    return released


async def _settle(root: Path, *, deadline: float) -> int:
    journal = OperationJournalRepository(storage_root=root)
    leases = OperationLeaseFilesystemRepository(storage_root=root)
    released = 0
    for lease in await leases.held():
        if time.monotonic() >= deadline:
            raise TimeoutError("earlier boot operation settlement budget exhausted")
        try:
            if await settle_earlier_boot_lease(
                lease=lease, journal=journal, events=journal, leases=leases, observed_at=now()
            ):
                released += 1
        except (RepositoryError, ValueError) as error:
            _LOGGER.warning(
                "earlier boot operation left unsettled operation=%s error=%s",
                lease.operation_id,
                type(error).__name__,
            )
    return released
