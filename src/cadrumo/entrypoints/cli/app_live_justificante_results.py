"""Typed JSON transport schemas for the live justificante service.

Core types:
:class:`~cadrumo.core.json_contract.OutputSchema`.
"""

from __future__ import annotations

from datetime import datetime

from ...application.calculations.observations_repository import ObservationSourceKind
from ...application.live.snapshot_base import SnapshotLifecycleState
from ...core.filing_year import FilingYear
from ...core.identity.aeat_csv import AeatCsv
from ...core.identity.aeat_expediente import AeatExpedienteId
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import FilingRecordId, SnapshotId
from ...core.json_contract import OutputSchema
from ...core.modelo import Modelo
from .app_live_payloads_support import JustificantePeriodToken


class JustificanteImportResult(OutputSchema):
    """Report the original PDF digest and the local filing evidence outcomes."""

    bucket_id: BucketId
    snapshot_id: SnapshotId
    modelo: Modelo
    filing_year: FilingYear
    period: JustificantePeriodToken
    expediente_id: AeatExpedienteId | None = None
    pdf_sha256: ContentDigest
    source_kind: ObservationSourceKind
    state: SnapshotLifecycleState
    captured_at: datetime
    justificante_metadata_registered: bool
    calendar_evidence_available: bool
    modelo_filing_record_required: bool
    filing_evidence_stamped: bool
    filing_record_id: FilingRecordId | None = None


class JustificanteCaptureResult(JustificanteImportResult):
    """Report the same evidence outcomes plus the CSV acquired by a live pull."""

    csv: AeatCsv


class JustificanteSnapshotSummaryPayload(OutputSchema):
    """Summary projection of one :class:`JustificanteCaptureSnapshot`.

    Used by :class:`JustificanteListResult` for active snapshots returned from
    :class:`JustificanteCaptureSnapshotService`.
    """

    snapshot_id: SnapshotId
    modelo: Modelo
    filing_year: FilingYear
    period: JustificantePeriodToken
    pdf_sha256: ContentDigest
    state: SnapshotLifecycleState
    captured_at: datetime


class JustificanteListResult(OutputSchema):
    """List result from :class:`JustificanteCaptureSnapshotService`, newest capture first.

    ``items`` contains :class:`JustificanteSnapshotSummaryPayload` projections
    of the active :class:`JustificanteCaptureSnapshot` records read from the
    active bucket, carrying the period token, :class:`SnapshotLifecycleState`,
    and raw-PDF hash needed to identify the official receipt without exposing
    the encrypted PDF bytes. ``next_cursor`` continues after them and is
    ``None`` after the last; ``total`` counts every active capture.
    """

    bucket_id: BucketId
    items: list[JustificanteSnapshotSummaryPayload]
    next_cursor: str | None
    total: int


class JustificanteViewResult(OutputSchema):
    """Detail view for one persisted :class:`JustificanteCaptureSnapshot`.

    The view resolves through :class:`JustificanteCaptureSnapshotService` and
    surfaces the AEAT expediente, CSV, official ``source_kind``,
    :class:`SnapshotLifecycleState`, and ``pdf_sha256`` so operators can
    reconcile the local evidence chain without printing the stored receipt body.
    """

    bucket_id: BucketId
    snapshot_id: SnapshotId
    modelo: Modelo
    filing_year: FilingYear
    period: JustificantePeriodToken
    expediente_id: AeatExpedienteId | None = None
    csv: AeatCsv
    pdf_sha256: ContentDigest
    source_kind: ObservationSourceKind
    state: SnapshotLifecycleState
    captured_at: datetime


__all__ = [
    "JustificanteCaptureResult",
    "JustificanteImportResult",
    "JustificanteListResult",
    "JustificanteSnapshotSummaryPayload",
    "JustificanteViewResult",
]
