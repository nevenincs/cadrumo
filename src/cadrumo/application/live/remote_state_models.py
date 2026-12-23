"""Typed report models for live AEAT filed-data and IVA remote-state services.

These frozen records are renderer-facing summaries, not raw evidence stores.
They carry typed :class:`~cadrumo.core.period.Period` values, secure-storage references,
redacted diagnostic fields, and counts/ids needed by CLI and workflow surfaces
after live capture has persisted the underlying observations.

See Also:
    :class:`cadrumo.application.live.remote_state_models.IvaRemoteStateAcquisitionReport`
        Combined read-only IVA remote-state acquisition result.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field

from ...core.identity.aeat_expediente import AeatExpedienteId
from ...core.identity.bucket import BucketId
from ...core.iva_compensation_provenance import IvaCompensationStateProvenance
from ...core.json_contract import Notice
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.iva_compensation.reconciliation import IvaCompensationDecisionReason
from ..modelo.filing_chain_reconciliation import FilingReconciliationResult
from ..storage.sync_runs.records import SyncRunRecordReference
from .errors import LiveIvaAcquisitionFailureMode

LiveIvaDiagnosticRef = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{12}$")]
"""A live-IVA diagnostic reference: the truncated digest printed for a redacted value.

Every value on this axis comes from ``evidence_ref`` in
:mod:`cadrumo.application.live.remote_state_outcomes`, which emits
``sha256:`` followed by the first twelve hex characters of the digest and
nothing else. The width is the whole point of that helper — two references are
comparable only if every producer truncates identically — so declaring the
shape here keeps a field that carries one from silently admitting a value no
producer emits, including an untruncated digest.

Deliberately narrower than
:data:`cadrumo.application.operations.models.OperationDiagnosticReference`, which
admits the twelve- and sixty-four-character forms because the operations
supervisor emits both. Nothing on this axis emits the long form.
"""


class FiledCaptureEvidenceTally(BaseModel):
    """What one filed-declaration capture produced, counted and referenced.

    Every filed-declaration capture report — single, bulk, and source-scoped —
    reports the same tally: how many observations were captured, where their
    encrypted stores and artefacts live, how much justificante and
    filing-evidence metadata was enrolled (including conflicts), and how many
    casillas and calculation observations came back.

    Declared once so the three reports cannot drift apart. A counter added to
    one report but forgotten on another would leave that capture path silently
    under-reporting its own evidence, which is precisely the divergence a
    single declaration prevents.
    """

    model_config = STRICT_FROZEN_CONFIG

    captured_count: int
    #: Units REACHED, counted in every mode. ``captured_count`` is the
    #: persisted-path tally and a preview leaves it at zero, so only this
    #: one can answer whether a limited sweep was truncated.
    reached_count: int = 0
    observation_paths: tuple[str, ...]
    #: The identifier each stored observation is addressed by, in the order of
    #: ``observation_paths``. It is what reconciliation takes to name an
    #: observation, so no caller derives it from a path.
    observation_ids: tuple[str, ...] = ()
    artefact_refs: tuple[str, ...]
    justificante_metadata_count: int = 0
    justificante_csvs: tuple[str, ...] = ()
    filing_evidence_stamped_count: int = 0
    filing_record_ids: tuple[str, ...] = ()
    filing_evidence_conflict_count: int = 0
    filing_evidence_conflict_record_ids: tuple[str, ...] = ()
    #: Per-observation capture advisories, each retaining the concrete cause.
    #:
    #: These are internal capture-report transport, not a command result
    #: payload: CLI entrypoints forward them on the shared envelope ``notices``
    #: channel. Keeping the lane on the shared tally means single, bulk, and
    #: source capture cannot silently diverge.
    evidence_notices: tuple[Notice, ...] = ()
    casilla_count: int
    calculation_observation_count: int
    calculation_observation_keys: tuple[str, ...]
    #: One filing-chain decision per reconciled AEAT register entry, in capture order.
    reconciliation_results: tuple[FilingReconciliationResult, ...] = ()


class FiledDataCaptureReport(FiledCaptureEvidenceTally):
    """Read-only filed-declaration capture report."""

    output_root: str
    modelo: str
    year: int


class FiledDataCaptureFailureRow(BaseModel):
    """One failed filed-declaration capture attempt in a bulk run."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    year: int
    period: Period | None = None
    expediente_id: AeatExpedienteId | None = None
    error_type: str
    message: str


class FiledCasillaSkipRow(BaseModel):
    """One casilla a filing carries that the registry channel cannot read.

    Sibling of :class:`FiledDataCaptureFailureRow` and keyed the same way, but a
    different kind of event: the capture succeeded and this row says what the
    artefact holds that could not be enrolled as an amount. A failure row says
    the capture did not happen.

    Carries no value, by the same rule as
    :class:`~adapters.outbound.aeat.sede.schema.ObservedCasillaSkip`: these casillas are
    the non-numeric ones, which include a referencia catastral and the
    taxpayer's address, and this row is built to be rendered.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    year: int
    period: Period | None = None
    expediente_id: AeatExpedienteId | None = None
    casilla_id: str
    label: str
    value_kind: str
    reason: str


class FiledCapturePairOutcome(BaseModel):
    """Actual register and capture facts for one planned modelo/year pair."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1, max_length=16)
    year: int
    walk_attempted: bool
    walk_completed: bool
    row_count: int = Field(ge=0)
    reached_count: int = Field(ge=0)
    captured_count: int = Field(ge=0)
    #: The listing is the answer an earlier sync got: the register was not asked for this pair now.
    listing_remembered: bool = False
    #: Listed declarations not read because they are already held.
    held_count: int = Field(default=0, ge=0)
    #: Listed declarations not read because the run's limit was met.
    limit_skipped_count: int = Field(default=0, ge=0)

    def require_consistent(self) -> None:
        """Refuse counters that cannot follow from the recorded walk facts."""
        if self.walk_attempted and self.listing_remembered:
            raise ValueError("a filed register listing is either asked for now or remembered")
        if self.walk_completed and not (self.walk_attempted or self.listing_remembered):
            raise ValueError("a completed filed register walk must have been attempted or remembered")
        if self.listing_remembered and not self.walk_completed:
            raise ValueError("a remembered filed register listing is a complete one")
        unread = self.held_count + self.limit_skipped_count
        if not self.walk_completed and (self.row_count or self.reached_count or self.captured_count or unread):
            raise ValueError("an incomplete filed register walk cannot report row or capture counts")
        if self.reached_count + unread > self.row_count or self.captured_count > self.reached_count:
            raise ValueError("filed pair capture counts exceed the rows actually reached")


class BulkFiledDataCaptureReport(FiledCaptureEvidenceTally):
    """Read-only bulk filed-declaration capture report."""

    output_root: str
    modelos: tuple[str, ...]
    year_from: int
    year_to: int
    failed_count: int
    pair_outcomes: tuple[FiledCapturePairOutcome, ...]
    sync_run_ref: SyncRunRecordReference | None = None
    failures: tuple[FiledDataCaptureFailureRow, ...] = ()
    skipped_casillas: tuple[FiledCasillaSkipRow, ...] = ()
    #: One advisory per re-captured filing whose casilla values this sweep
    #: changed, read before each upsert while the prior values still existed.
    recapture_notices: tuple[Notice, ...] = ()
    #: True when the sweep ran as a preview: it read AEAT and computed the
    #: recapture advisories above, and wrote nothing.
    dry_run: bool = False

    @property
    def asked_pair_count(self) -> int:
        """Return how many pairs the register was asked for in this run."""
        return sum(1 for pair in self.pair_outcomes if pair.walk_attempted)

    @property
    def remembered_pair_count(self) -> int:
        """Return how many pairs were read from an earlier sync's answer instead of asked."""
        return sum(1 for pair in self.pair_outcomes if pair.listing_remembered)

    @property
    def held_count(self) -> int:
        """Return how many listed declarations were not read because they are already held."""
        return sum(pair.held_count for pair in self.pair_outcomes)

    @property
    def limit_skipped_count(self) -> int:
        """Return how many listed declarations were not read because the limit was met."""
        return sum(pair.limit_skipped_count for pair in self.pair_outcomes)

    def require_consistent(self) -> None:
        """Require exact pair identities and totals independent of calculation-key deduplication."""
        _require_bulk_year_range(self)
        _require_bulk_pair_scope(self)
        _require_bulk_pair_totals(self)
        _require_bulk_observation_paths(self)
        _require_bulk_preview_is_unpersisted(self)


def _require_bulk_year_range(report: BulkFiledDataCaptureReport) -> None:
    if report.year_from > report.year_to:
        raise ValueError("filed bulk accounting has an inverted year range")


def _require_bulk_pair_scope(report: BulkFiledDataCaptureReport) -> None:
    coordinates: set[tuple[str, int]] = set()
    for pair in report.pair_outcomes:
        pair.require_consistent()
        coordinate = (pair.modelo, pair.year)
        if coordinate in coordinates:
            raise ValueError("filed bulk accounting repeats a modelo/year coordinate")
        coordinates.add(coordinate)
    expected = tuple(
        (modelo, year) for modelo in report.modelos for year in range(report.year_to, report.year_from - 1, -1)
    )
    actual = tuple((pair.modelo, pair.year) for pair in report.pair_outcomes)
    if actual != expected:
        raise ValueError("filed bulk accounting does not match its complete planned scope and order")


def _require_bulk_pair_totals(report: BulkFiledDataCaptureReport) -> None:
    if sum(pair.reached_count for pair in report.pair_outcomes) != report.reached_count:
        raise ValueError("filed bulk reached count disagrees with its pair accounting")
    if sum(pair.captured_count for pair in report.pair_outcomes) != report.captured_count:
        raise ValueError("filed bulk captured count disagrees with its pair accounting")


def _require_bulk_observation_paths(report: BulkFiledDataCaptureReport) -> None:
    if report.captured_count != len(report.observation_paths):
        raise ValueError("filed bulk captured count disagrees with its persisted observation paths")


def _require_bulk_preview_is_unpersisted(report: BulkFiledDataCaptureReport) -> None:
    if report.dry_run and (
        report.captured_count
        or report.sync_run_ref is not None
        or report.calculation_observation_count
        or report.calculation_observation_keys
    ):
        raise ValueError("filed bulk preview cannot report persisted observations or provenance")


class ExpedientesBulkCaptureFailureRow(BaseModel):
    """One failed expedientes register walk in a bulk run."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    year: int
    error_type: str
    message: str


class ExpedientesBulkCaptureReport(BaseModel):
    """Read-only bulk expedientes snapshot capture report."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: BucketId
    modelos: tuple[str, ...]
    year_from: int
    year_to: int
    captured_snapshot_count: int
    declaration_count: int
    snapshot_ids: tuple[str, ...]
    newly_persisted: bool = False
    failures: tuple[ExpedientesBulkCaptureFailureRow, ...] = ()


class SourceFiledDataCaptureReport(FiledCaptureEvidenceTally):
    """Read-only source-observation capture report for one target filing."""

    output_root: str
    target_modelo: str
    target_year: int
    target_period: Period


class IvaWalletCaptureReport(BaseModel):
    """Read-only IVA compensation wallet capture report."""

    model_config = STRICT_FROZEN_CONFIG

    taxpayer_ref: str
    target_year: int
    target_period: Period
    observation_path: str
    decision_key: str
    row_count: int
    total_pending: str
    selected_authority: str
    selected_amount: str | None
    local_recurrence_amount: str | None
    divergence: str
    blocked: bool
    captured_at: datetime


class IvaCompensationHistoryRow(BaseModel):
    """One secure stored Modelo 303 IVA compensation history row."""

    model_config = STRICT_FROZEN_CONFIG

    year: int
    period: Period
    provenance: IvaCompensationStateProvenance
    register_status: str | None
    presented_at: datetime
    prior_pending_amount: str | None
    applied_amount: str | None
    pending_for_later_amount: str | None
    period_result_amount: str | None
    final_result_amount: str | None
    generated_amount: str
    available_end_amount: str


class IvaCompensationCarryForwardLotRow(BaseModel):
    """One CLI-safe IVA compensation carry-forward lot."""

    model_config = STRICT_FROZEN_CONFIG

    taxpayer_ref: str
    source_filing_year: int
    source_period: Period
    generated_amount: str
    applied_amount: str
    remaining_amount: str
    age_years: int
    expiry_review_state: str
    source_observation_key: str


class IvaWalletAuthorityDecisionRow(BaseModel):
    """One persisted wallet/local/override authority decision for CLI display."""

    model_config = STRICT_FROZEN_CONFIG

    taxpayer_ref: str
    target_year: int
    target_period: Period
    selected_authority: str
    selected_amount: str | None
    wallet_amount: str | None
    local_recurrence_amount: str | None
    override_amount: str | None
    divergence: str
    blocked: bool
    stale_wallet: bool
    reason_identity: IvaCompensationDecisionReason
    operator_explanation: str | None
    wallet_captured_at: datetime | None
    decided_at: datetime
    authority_sources: tuple[str, ...] = ()


class IvaCompensationHistoryReport(BaseModel):
    """Profile-local IVA compensation history report."""

    model_config = STRICT_FROZEN_CONFIG

    row_count: int
    rows: tuple[IvaCompensationHistoryRow, ...]
    as_of_year: int
    carry_forward_lot_count: int
    carry_forward_lots: tuple[IvaCompensationCarryForwardLotRow, ...] = ()
    unallocated_applied_amount: str
    authority_decision_count: int
    authority_decisions: tuple[IvaWalletAuthorityDecisionRow, ...] = ()


class IvaCompensationHistoryCaptureReport(BaseModel):
    """Read-only multi-year Modelo 303 IVA compensation history capture report."""

    model_config = STRICT_FROZEN_CONFIG

    output_root: str
    year_from: int
    year_to: int
    captured_count: int
    observation_paths: tuple[str, ...]
    artefact_refs: tuple[str, ...]
    casilla_count: int
    calculation_observation_count: int
    calculation_observation_keys: tuple[str, ...]
    reloaded_history_count: int
    reloaded_rows: tuple[IvaCompensationHistoryRow, ...]
    failed_declaration_count: int = 0
    failed_declarations: tuple[str, ...] = ()


class LiveIvaReadSurface(StrEnum):
    """Read-only IVA remote-state surfaces acquired from AEAT."""

    FILED_HISTORY = "filed_history"
    WALLET_CARTERA = "wallet_cartera"


class LiveIvaReadStatus(StrEnum):
    """Per-surface outcome for one live IVA read attempt."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"


class LiveIvaReadOutcome(BaseModel):
    """Redacted per-surface acquisition outcome."""

    model_config = STRICT_FROZEN_CONFIG

    surface: LiveIvaReadSurface
    status: LiveIvaReadStatus
    outcome_mode: LiveIvaAcquisitionFailureMode = LiveIvaAcquisitionFailureMode.UNKNOWN
    failure_mode: LiveIvaAcquisitionFailureMode | None = None
    failure_type: str | None = None
    failure_context: dict[str, object] | None = None
    captured_count: int | None = None
    calculation_observation_count: int | None = None


class LiveIvaAuthOutcome(BaseModel):
    """Redacted authentication outcome for a live IVA acquisition."""

    model_config = STRICT_FROZEN_CONFIG

    status: LiveIvaReadStatus
    outcome_mode: LiveIvaAcquisitionFailureMode
    failure_mode: LiveIvaAcquisitionFailureMode | None = None
    failure_type: str | None = None
    diagnostic_ref: LiveIvaDiagnosticRef | None = None
    provider_kind: str | None = None
    reused_persisted_session: bool | None = None
    fresh: bool | None = None


class IvaRemoteStateAcquisitionReport(BaseModel):
    """Combined read-only IVA remote-state acquisition report."""

    model_config = STRICT_FROZEN_CONFIG

    acquisition_manifest_id: str | None = None
    output_root: str
    year_from: int
    year_to: int
    target_year: int
    target_period: Period
    auth: LiveIvaAuthOutcome
    filed_history: IvaCompensationHistoryCaptureReport | None
    wallet: IvaWalletCaptureReport | None
    outcomes: tuple[LiveIvaReadOutcome, ...]

    @property
    def filed_history_succeeded(self) -> bool:
        """Return ``True`` when the filed-history surface outcome is ``SUCCEEDED``."""
        return any(
            outcome.surface is LiveIvaReadSurface.FILED_HISTORY and outcome.status is LiveIvaReadStatus.SUCCEEDED
            for outcome in self.outcomes
        )

    @property
    def wallet_succeeded(self) -> bool:
        """Return ``True`` when the wallet-cartera surface outcome is ``SUCCEEDED``."""
        return any(
            outcome.surface is LiveIvaReadSurface.WALLET_CARTERA and outcome.status is LiveIvaReadStatus.SUCCEEDED
            for outcome in self.outcomes
        )


class IvaRemoteStateAcquisitionSurfaceManifest(BaseModel):
    """One persisted redacted surface outcome from a live IVA acquisition."""

    model_config = STRICT_FROZEN_CONFIG

    surface: LiveIvaReadSurface
    status: LiveIvaReadStatus
    outcome_mode: LiveIvaAcquisitionFailureMode = LiveIvaAcquisitionFailureMode.UNKNOWN
    failure_mode: LiveIvaAcquisitionFailureMode | None = None
    failure_type: str | None = None
    failure_context: dict[str, object] | None = None
    captured_count: int | None = None
    calculation_observation_count: int | None = None
    reloaded_history_count: int | None = None
    wallet_row_count: int | None = None
    decision_ref: str | None = None
    selected_authority: str | None = None
    divergence: str | None = None
    blocked: bool | None = None


class IvaRemoteStateAcquisitionManifest(BaseModel):
    """Encrypted profile-local manifest for one read-only live IVA acquisition."""

    model_config = STRICT_FROZEN_CONFIG

    acquisition_id: str
    captured_at: datetime
    year_from: int
    year_to: int
    target_year: int
    target_period: Period
    auth: LiveIvaAuthOutcome
    filed_history_succeeded: bool
    wallet_succeeded: bool
    surfaces: tuple[IvaRemoteStateAcquisitionSurfaceManifest, ...]


__all__ = [
    "BulkFiledDataCaptureReport",
    "ExpedientesBulkCaptureFailureRow",
    "ExpedientesBulkCaptureReport",
    "FiledCapturePairOutcome",
    "FiledCasillaSkipRow",
    "FiledDataCaptureFailureRow",
    "FiledDataCaptureReport",
    "IvaCompensationCarryForwardLotRow",
    "IvaCompensationHistoryCaptureReport",
    "IvaCompensationHistoryReport",
    "IvaCompensationHistoryRow",
    "IvaRemoteStateAcquisitionManifest",
    "IvaRemoteStateAcquisitionReport",
    "IvaRemoteStateAcquisitionSurfaceManifest",
    "IvaWalletAuthorityDecisionRow",
    "IvaWalletCaptureReport",
    "LiveIvaAuthOutcome",
    "LiveIvaReadOutcome",
    "LiveIvaReadStatus",
    "LiveIvaReadSurface",
    "SourceFiledDataCaptureReport",
]
