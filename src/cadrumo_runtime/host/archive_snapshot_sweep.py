"""Runtime-owned boot removal of plaintext archive snapshots that a crashed export left under the storage root."""

from __future__ import annotations

import logging
from pathlib import Path

from cadrumo.adapters.persistence.storage.custody.archive_snapshot_scratch import sweep_abandoned_archive_snapshots
from cadrumo.core.diagnostic_log import diagnostic_event
from cadrumo.core.logging import get_logger

_LOGGER = get_logger(__name__)


def sweep_archive_snapshots_at_boot(root: Path) -> int | None:
    """Remove the snapshots no running export holds under ``root``, without raising; return how many, or ``None``.

    A crashed export's decrypted snapshot must not wait for that profile's next export, so the runtime
    sweeps once before it admits any connection. A snapshot whose hold is locked belongs to a running
    export and stays. Only the count, or a failure's type name, is logged: never a path or a content.
    A failure never stops boot; the next export's own sweep tries again.
    """
    try:
        removed = sweep_abandoned_archive_snapshots(root)
    except Exception as error:
        diagnostic_event(
            _LOGGER,
            "archive_snapshot_sweep_skipped",
            fields={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        return None
    diagnostic_event(_LOGGER, "archive_snapshot_sweep", fields={"item_count": removed}, level=logging.INFO)
    return removed
