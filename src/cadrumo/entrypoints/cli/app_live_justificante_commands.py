"""Behavior handlers for exact-profile live justificante operations.

Pull uses the registered capture operation, and import takes its expected code
on the local import operation's protected input. List and view read persisted
snapshots through their registered operations.
"""

from __future__ import annotations

from pathlib import Path

import typer
from pydantic import SecretStr

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import bound_profile_client
from cadrumo_client.commands.secure_input import (
    MachineSecretPayload,
    read_machine_secret_payload,
    select_machine_secret_channel,
)

from ...application.live.justificante_capture_operation import (
    JustificanteCapturePublicResultV1,
    JustificanteImportPublicResultV1,
)
from ...core.aeat_csv import is_aeat_csv, normalise_aeat_csv
from ...core.modelo import Modelo
from ...core.period import Period, PeriodError
from .common import emit_envelope
from .operation_justificante_capture import capture_justificante_for_cli, import_justificante_for_cli

_IMPORT_CSV_HELP = "cli.app.live.justificante.import_csv_help"


class JustificanteImportSecrets(MachineSecretPayload):
    """Expected CSV supplied separately from the profile's authentication."""

    csv: SecretStr


def _period_option(period: str, *, year: int) -> Period:
    try:
        return Period.from_year_and_code(year, period)
    except PeriodError as exc:
        raise typer.BadParameter(f"invalid AEAT period {period!r} for year {year}") from exc


def justificante_pull(
    ctx: typer.Context,
    modelo: str,
    year: int,
    period: str,
) -> None:
    """Pull one signed AEAT receipt through the exact-profile worker."""
    persisted = capture_justificante_for_cli(
        ctx,
        profile_id=bound_profile_client(ctx).profile_id,
        modelo=modelo,
        year=year,
        period=_period_option(period, year=year),
    ).projection
    _emit_capture(ctx, persisted)


def justificante_import(
    ctx: typer.Context,
    modelo: str,
    year: int,
    period: str,
    file: Path,
    secrets_stdin: bool = False,
    secrets_fd: int | None = None,
) -> None:
    """Import a held receipt after reading its expected CSV on a protected channel."""
    selection = select_machine_secret_channel(secrets_stdin=secrets_stdin, secrets_fd=secrets_fd)
    if selection is None:
        raise CliRefusedBoundaryError(translated_message=_IMPORT_CSV_HELP)
    payload = read_machine_secret_payload(JustificanteImportSecrets, selection=selection)
    csv = normalise_aeat_csv(payload.csv.get_secret_value())
    if not is_aeat_csv(csv):
        raise CliRefusedBoundaryError(translated_message=_IMPORT_CSV_HELP)
    persisted = import_justificante_for_cli(
        ctx,
        profile_id=bound_profile_client(ctx).profile_id,
        modelo=modelo,
        period=_period_option(period, year=year),
        source_path=str(file.absolute()),
        expected_csv=csv,
    )
    _emit_capture(ctx, persisted)


def _emit_capture(ctx: typer.Context, persisted: JustificanteImportPublicResultV1) -> None:
    from .app_live_justificante_results import JustificanteCaptureResult, JustificanteImportResult

    bucket_id = str(persisted.bucket_id)
    summary = JustificanteImportResult(
        bucket_id=bucket_id,
        snapshot_id=persisted.snapshot_id,
        modelo=Modelo(persisted.modelo),
        filing_year=persisted.filing_year,
        period=persisted.period,
        expediente_id=persisted.expediente_id,
        pdf_sha256=persisted.pdf_sha256,
        source_kind=persisted.source_kind,
        state=persisted.state,
        captured_at=persisted.captured_at,
        justificante_metadata_registered=persisted.justificante_metadata_registered,
        calendar_evidence_available=persisted.calendar_evidence_available,
        modelo_filing_record_required=persisted.modelo_filing_record_required,
        filing_evidence_stamped=persisted.filing_evidence_stamped,
        filing_record_id=persisted.filing_record_id,
    )
    lines = [
        f"bucket\t{bucket_id}",
        f"snapshot_id\t{persisted.snapshot_id}",
        f"modelo\t{persisted.modelo}",
        f"filing_year\t{persisted.filing_year}",
        f"period\t{persisted.period}",
        f"expediente_id\t{persisted.expediente_id}",
        f"pdf_sha256\t{persisted.pdf_sha256}",
        f"source_kind\t{persisted.source_kind}",
        f"captured_at\t{persisted.captured_at.isoformat()}",
        f"justificante_metadata_registered\t{str(persisted.justificante_metadata_registered).lower()}",
        f"calendar_evidence_available\t{str(persisted.calendar_evidence_available).lower()}",
        f"modelo_filing_record_required\t{str(persisted.modelo_filing_record_required).lower()}",
        f"filing_evidence_stamped\t{str(persisted.filing_evidence_stamped).lower()}",
    ]
    if persisted.filing_record_id is not None:
        lines.append(f"filing_record_id\t{persisted.filing_record_id}")
    elif isinstance(persisted, JustificanteCapturePublicResultV1):
        lines.append(
            "modelo_filing_record_import\t"
            "aeat app modelo filing-record import WORK_UNIT_ID --evidence-kind aeat_live_capture "
            "--secrets-stdin",
        )
    if isinstance(persisted, JustificanteCapturePublicResultV1):
        result = JustificanteCaptureResult(**summary.model_dump(), csv=persisted.csv)
        emit_envelope(ctx, command="app.live.justificante.pull", result=result, lines=lines)
    else:
        emit_envelope(ctx, command="app.live.justificante.import", result=summary, lines=lines)


def justificante_list(
    ctx: typer.Context, limit: int | None = None, cursor: str | None = None, all_rows: bool = False
) -> None:
    """List the active receipt summaries returned by the registered profile read, newest first.

    The read serves one page; ``--all`` follows its cursors. Rows are projected
    into the :class:`JustificanteListResult` envelope.
    """
    from ...application.live.justificante_read_operation import JustificanteListPublicResultV1
    from ...application.live.snapshot_base import SnapshotLifecycleState
    from .app_live_justificante_results import JustificanteListResult, JustificanteSnapshotSummaryPayload
    from .operation_justificante_read import read_justificante_list_for_cli
    from .page_options import page_more_line, read_cli_page

    totals: list[int] = []
    bucket_ids: set[str] = set()

    def fetch(page_limit: int | None, page_cursor: str | None) -> JustificanteListPublicResultV1:
        projection = read_justificante_list_for_cli(ctx, limit=page_limit, cursor=page_cursor).projection
        bucket_ids.add(projection.bucket_id)
        totals.append(projection.total)
        return projection

    rows, next_cursor = read_cli_page(fetch, limit=limit, cursor=cursor, all_rows=all_rows)
    (bucket_id,) = bucket_ids
    total = totals[-1]
    result = JustificanteListResult(
        bucket_id=bucket_id,
        next_cursor=next_cursor,
        total=total,
        items=[
            JustificanteSnapshotSummaryPayload(
                snapshot_id=row.snapshot_id,
                modelo=Modelo(row.modelo),
                filing_year=row.filing_year,
                period=row.period,
                pdf_sha256=row.pdf_sha256,
                state=SnapshotLifecycleState(row.state),
                captured_at=row.captured_at,
            )
            for row in rows
        ],
    )
    lines = [f"bucket\t{bucket_id}", f"total\t{total}"]
    for row in rows:
        lines.append(f"{row.snapshot_id}\t{row.modelo}\t{row.filing_year}\t{row.period}\t{row.captured_at.isoformat()}")
    more = page_more_line(next_cursor)
    if more is not None:
        lines.append(more)
    emit_envelope(ctx, command="app.live.justificante.list", result=result, lines=lines)


def justificante_view(
    ctx: typer.Context,
    snapshot_id: str,
) -> None:
    """Show one receipt provenance record through the registered profile read.

    The bounded result is emitted as :class:`JustificanteViewResult`.
    """
    from ...application.calculations.observations_repository import ObservationSourceKind
    from ...application.live.snapshot_base import SnapshotLifecycleState
    from .app_live_justificante_results import JustificanteViewResult
    from .operation_justificante_read import read_justificante_show_for_cli

    record = read_justificante_show_for_cli(ctx, snapshot_id=snapshot_id).projection
    bucket_id = record.bucket_id
    result = JustificanteViewResult(
        bucket_id=bucket_id,
        snapshot_id=record.snapshot_id,
        modelo=Modelo(record.modelo),
        filing_year=record.filing_year,
        period=record.period,
        expediente_id=record.expediente_id,
        csv=record.csv,
        pdf_sha256=record.pdf_sha256,
        source_kind=ObservationSourceKind(record.source_kind),
        state=SnapshotLifecycleState(record.state),
        captured_at=record.captured_at,
    )
    lines = [
        f"bucket\t{bucket_id}",
        f"snapshot_id\t{record.snapshot_id}",
        f"modelo\t{record.modelo}",
        f"filing_year\t{record.filing_year}",
        f"period\t{record.period}",
        f"expediente_id\t{record.expediente_id}",
        f"pdf_sha256\t{record.pdf_sha256}",
        f"source_kind\t{record.source_kind}",
        f"state\t{record.state}",
        f"captured_at\t{record.captured_at.isoformat()}",
    ]
    emit_envelope(ctx, command="app.live.justificante.view", result=result, lines=lines)


__all__ = [
    "JustificanteImportSecrets",
    "justificante_import",
    "justificante_list",
    "justificante_pull",
    "justificante_view",
]
