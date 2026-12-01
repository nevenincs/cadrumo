"""Behavior handler for the local AEAT sync status command.

The command submits the registered ``live.sync.status`` read and renders what
the backend served: each area's state and last successful capture, the filed
rows, the wallet target and the read notifications whose documents are not yet
held. It reads stored captures only and contacts no AEAT service.
"""

from __future__ import annotations

from typing import Final

import typer

from ...application.aeat_sync.workspace import AeatSyncAreaState, AeatSyncAreaStatusV1, AeatSyncStatusArea
from ...core.i18n.render import tr
from .app_live_sync_results import SyncStatusResult
from .common import emit_envelope
from .operation_sync_status import read_sync_status_for_cli

_AREA_NAME_LOCALE_KEYS: Final[dict[AeatSyncStatusArea, str]] = {
    AeatSyncStatusArea.CENSUS: "desktop.aeat_sync.area.census.name",
    AeatSyncStatusArea.IDENTITY_CHECKS: "desktop.aeat_sync.area.identity.name",
    AeatSyncStatusArea.NOTIFICATIONS: "desktop.aeat_sync.area.notifications.name",
    AeatSyncStatusArea.IVA_WALLET: "desktop.aeat_sync.area.iva.name",
    AeatSyncStatusArea.FILED_DECLARATIONS: "desktop.aeat_sync.area.filed.name",
    AeatSyncStatusArea.EXPEDIENTES: "desktop.aeat_sync.area.expedientes.name",
    AeatSyncStatusArea.BORRADOR_100: "desktop.aeat_sync.area.borrador.name",
}
_STATE_LOCALE_KEYS: Final[dict[AeatSyncAreaState, str]] = {
    AeatSyncAreaState.NEVER_BROUGHT: "cli.app.live.sync.status.state.never_brought",
    AeatSyncAreaState.CURRENT: "cli.app.live.sync.status.state.current",
    AeatSyncAreaState.POSSIBLY_STALE: "cli.app.live.sync.status.state.possibly_stale",
    AeatSyncAreaState.UNAVAILABLE: "cli.app.live.sync.status.state.unavailable",
}
_FRESHNESS_LOCALE_KEYS: Final[dict[AeatSyncAreaState, str]] = {
    AeatSyncAreaState.CURRENT: "cli.app.live.sync.status.freshness.within_horizon",
    AeatSyncAreaState.POSSIBLY_STALE: "cli.app.live.sync.status.freshness.out_of_date",
}
_NOT_SERVED: Final = "-"


def _area_line(area: AeatSyncAreaStatusV1) -> str:
    """Render one area's served state; freshness is the state the backend judged."""
    freshness_key = _FRESHNESS_LOCALE_KEYS.get(area.state)
    return "\t".join(
        (
            tr(_AREA_NAME_LOCALE_KEYS[area.area]),
            tr(_STATE_LOCALE_KEYS[area.state]),
            _NOT_SERVED if area.last_brought_at is None else area.last_brought_at.isoformat(),
            _NOT_SERVED if freshness_key is None else tr(freshness_key),
        )
    )


def sync_status(ctx: typer.Context) -> None:
    """Show what Cadrumo holds from each AEAT area, without contacting AEAT.

    The registered exact-profile read serves the areas in the order a run
    brings them; the typed status is emitted unchanged as the JSON result.
    """
    projection = read_sync_status_for_cli(ctx).projection
    status = projection.status
    result = SyncStatusResult(bucket_id=projection.bucket_id, status=status)
    lines = [f"bucket\t{projection.bucket_id}", *(_area_line(area) for area in status.areas)]
    for area in status.areas:
        if area.filed_rows is not None:
            lines.append(f"{tr('cli.app.live.sync.status.filed_rows')}\t{len(area.filed_rows)}")
    target = status.iva_wallet_target
    if target is not None:
        lines.append(f"{tr('cli.app.live.sync.status.wallet_target')}\t{target.filing_year}\t{target.period}")
    lines.append(f"{tr('cli.app.live.sync.status.documents_pending')}\t{len(status.notification_documents)}")
    emit_envelope(ctx, command="app.live.sync.status", result=result, lines=lines)


__all__ = ["sync_status"]
