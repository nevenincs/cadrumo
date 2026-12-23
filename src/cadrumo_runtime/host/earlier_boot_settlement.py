"""Runtime-owned release of the operation leases an earlier boot of this storage root left held."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.application.operations.terminated_owner import settle_earlier_boot_lease
from cadrumo.core.diagnostic_log import DiagnosticValue, diagnostic_error_fields, diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo.core.time.clock import now

_LOGGER = get_logger(__name__)

EARLIER_BOOT_SETTLEMENT_SECONDS = 10.0
"""The longest startup waits on this pass; what is left is settled by ordinary lapse reconciliation."""


@dataclass
class _SettlementProgress:
    """How far one pass got, so its diagnostic names the phase that spent the time."""

    started: float
    listed: int | None = None
    listing_ms: int | None = None
    examined: int = 0
    released: int = 0
    skipped: int = 0

    def fields(self) -> dict[str, DiagnosticValue]:
        return {
            "item_count": self.released,
            "lease_count": self.listed,
            "examined_count": self.examined,
            "skipped_count": self.skipped,
            "listing_ms": self.listing_ms,
            "elapsed_ms": round((time.monotonic() - self.started) * 1000),
        }


def settle_earlier_boot_operations(root: Path) -> int | None:
    """Release every operation lease an earlier boot left held under ``root``, without raising.

    Call only once this runtime owns the root's endpoint and before it admits
    any connection. An earlier boot's workers ended with its runtime, so a
    lease held now has a dead owner. Without this pass that owner's
    unfinished operation held its subject until its lease expired, and its
    lease names no instant a person could wait for. Each lease is settled on
    its own. A record this build cannot read, or reads only by ignoring
    members a newer build wrote, is never written: its lease is kept, holding
    its subject, and it is logged by operation and counted as skipped. The
    budget bounds the listing and every step, not only the gaps between
    leases. Returns how many leases were released, or ``None`` when the pass
    could not list them or ran out of budget.
    """
    progress = _SettlementProgress(started=time.monotonic())
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_settle(root, progress))
    except Exception as error:
        diagnostic_event(
            _LOGGER,
            "earlier_boot_operations_unsettled",
            fields={**diagnostic_error_fields(error), **progress.fields()},
            level=logging.WARNING,
        )
        return None
    finally:
        # Unlike ``asyncio.run``, closing does not join the worker thread of a step the budget cut short:
        # that one bounded file or lock call finishes on its own, and nothing after it runs.
        loop.close()
    diagnostic_event(_LOGGER, "earlier_boot_operations_settled", fields=progress.fields(), level=logging.INFO)
    return progress.released


async def _settle(root: Path, progress: _SettlementProgress) -> None:
    journal = OperationJournalRepository(storage_root=root)
    leases = OperationLeaseFilesystemRepository(storage_root=root)
    async with asyncio.timeout(EARLIER_BOOT_SETTLEMENT_SECONDS):
        held = await leases.held()
        progress.listed = len(held)
        progress.listing_ms = round((time.monotonic() - progress.started) * 1000)
        for lease in held:
            progress.examined += 1
            try:
                if await settle_earlier_boot_lease(
                    lease=lease, journal=journal, events=journal, leases=leases, observed_at=now()
                ):
                    progress.released += 1
            except (RepositoryError, ValueError) as error:
                progress.skipped += 1
                _LOGGER.warning(
                    "earlier boot operation left unsettled operation=%s error=%s",
                    lease.operation_id,
                    type(error).__name__,
                )
