"""Auxiliary modelo payload schemas split from the main modelo registry.

These strict :class:`OutputSchema` subclasses
are referenced as deferred public schema targets by production-authored CommandSpec
and imported directly by the work-history and workflow-run emitters;
:mod:`modelo_results` nests the shared rows it needs. Validated results enter
:class:`SchemaEnvelope` through
:func:`emit_envelope`.

The application/modelo and workflow services remain authoritative for
work-unit event history and workflow runs; this module only pins CLI
transport shapes.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import NonNegativeInt

from ...application.workflow.run_models import (
    SiteHealthAlert,
    WorkflowObligationFacts,
    WorkflowStage,
    WorkflowStepDetails,
)
from ...core.aggregation import RetencionClave
from ...core.identifier_grammar import NamespacedId
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import WorkUnitId
from ...core.json_contract import OutputSchema, ResolvedPreconditionAction
from ...domain.buckets.event import (
    BucketActorLabel,
    BucketEventId,
    BucketEventObjectType,
    BucketEventType,
    BucketObjectId,
)
from .decimal_wire import NonNegativeDecimalWireText


class WithholdingClaveBreakdownPayload(OutputSchema):
    """One per-clave retención row of an annual withholding summary's reconciliation breakdown.

    JSON projection of
    :class:`WithholdingClaveBreakdown`: the
    ``clave`` keeps its typed, registry-projected :class:`RetencionClave`
    token (the AEAT clave-de-percepción axis) and the magnitudes are
    rendered as canonical decimal strings. Imported by
    :mod:`modelo_results` so the
    :class:`ModeloAggregateResult`
    envelope can carry the breakdown that lets an operator reconcile an annual
    summary's retención totals, such as Modelo 190's, against the per-clave
    figures of the periodic filings its calculation reads.
    """

    clave: RetencionClave
    percepcion_count: NonNegativeInt
    percibido_total: NonNegativeDecimalWireText
    retencion_total: NonNegativeDecimalWireText


class WorkUnitHistoryEventPayload(OutputSchema):
    """One event row in a work-unit history stream."""

    event_id: BucketEventId
    occurred_at: datetime
    event_type: BucketEventType
    object_type: BucketEventObjectType
    object_id: BucketObjectId
    actor: BucketActorLabel
    payload: dict[str, str]


class WorkHistoryResult(OutputSchema):
    """Work-unit event history result."""

    operation: str = "modelo.work.history"
    bucket_id: BucketId
    work_unit_id: WorkUnitId
    event_count: int
    events: list[WorkUnitHistoryEventPayload]


class WorkflowRunSummaryPayload(OutputSchema):
    """Compact workflow-run row returned by ``modelo.work.runs``."""

    run_id: str
    modelo: str | None
    period: str | None
    final_stage: str
    aborted_reason: str | None
    started_at: str
    summary: str
    action: ResolvedPreconditionAction | None = None


class WorkflowRunPayload(WorkflowRunSummaryPayload):
    """One localized view of a locale-neutral persisted workflow run.

    The human summary is derived only at this transport boundary. Its stable
    source key and closed typed facts remain visible beside the canonical
    schema-resolved action DTO; no persisted prose or free-form recovery
    instruction crosses into this payload.
    """

    run_id: str
    modelo: str | None
    period: str | None
    final_stage: str
    aborted_reason: str | None
    started_at: str
    obligation: WorkflowObligationFacts | None
    summary_stage: WorkflowStage | None
    summary_locale_key: NamespacedId
    summary_details: WorkflowStepDetails | None = None
    site_health_alert: SiteHealthAlert | None = None
    summary: str
    action: ResolvedPreconditionAction | None = None


class WorkRunsResult(OutputSchema):
    """One page of workflow runs returned by the ``modelo.work.runs`` leaf, newest recorded first.

    Rows mirror persisted :class:`WorkflowResult` records, with the cursor of
    the page after them and the profile's total.
    """

    operation: str = "modelo.work.runs"
    items: list[WorkflowRunSummaryPayload]
    next_cursor: str | None = None
    total: NonNegativeInt


class WorkRunResult(OutputSchema):
    """Detailed persisted workflow run returned by ``modelo.work.run``.

    Nested obligation and site-health records are flattened so this singular
    read preserves their operator-relevant facts without advertising their
    unrelated recursive schema graphs.
    """

    operation: str = "modelo.work.run"
    run_id: str
    modelo: str | None
    period: str | None
    final_stage: str
    aborted_reason: str | None
    started_at: str
    obligation_opens_on: str | None = None
    obligation_closes_on: str | None = None
    obligation_status: str | None = None
    summary_stage: WorkflowStage | None
    summary_locale_key: NamespacedId
    site_health_stage: str | None = None
    site_health_state: str | None = None
    site_health_observed_at: str | None = None
    site_health_http_status: int | None = None
    site_health_retry_after_seconds: int | None = None
    site_health_detected_marker_count: int | None = None
    summary: str
    action: ResolvedPreconditionAction | None = None


class WorkRunDetailsResult(OutputSchema):
    """Bounded terminal-step facts for one persisted workflow run.

    Values retain the persisted JSON primitives while ``kind`` remains the
    discriminator operators use to interpret the closed workflow detail shape.
    """

    operation: str = "modelo.work.run_details"
    run_id: str
    summary_stage: WorkflowStage | None
    summary_locale_key: NamespacedId
    summary_detail_kind: str | None = None
    summary_detail_facts: dict[str, str | int | bool | list[str] | None] | None = None
