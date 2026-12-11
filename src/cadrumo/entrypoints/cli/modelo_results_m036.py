"""M036 declaration, reconcile-history, and IVA-wallet-correction payloads.

Split from :mod:`modelo_results` to keep each module
within the line budget. Each class is a strict
:class:`OutputSchema` subclass referenced through
CommandSpec schema authority and imported directly by the M036, reconcile
and IVA-wallet commands. Validated results enter
:class:`SchemaEnvelope` through
:func:`emit_envelope`.

The application modelo facade remains authoritative for
:class:`M036DeclarationResult`,
:class:`ModeloReconciliationHistoryEntry`, and
:func:`correct_iva_compensation_period_for_bucket`;
this module only documents their CLI transport projections.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import NonNegativeInt

from ...application.modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from ...application.modelo.reconciliation_records import (
    ModeloReconciliationAdvisory,
    ModeloReconciliationDiff,
    ModeloReconciliationVerdict,
)
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.identity.profile import ProfileId
from ...core.iva_compensation_provenance import IvaCompensationStateProvenance
from ...core.json_contract import OutputSchema
from ...core.period import Period
from ...domain.buckets.event import BucketEventId
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.modelos.filing_text import ModeloActorLabel


class M036DeclarationRecordResult(OutputSchema):
    """Envelope payload for the ``aeat app modelo m036 {alta,modificacion,baja}`` verbs.

    All three verbs share a single typed contract: the result is the
    persisted declaration record's content-address + scope + canonical
    fields, as strings (the CLI envelope is JSON-serialisable). The
    application-side typed record is
    :class:`M036DeclarationResult`, scoped by the emitted :obj:`BucketId`.
    """

    declaration_id: str
    bucket_id: BucketId
    profile_id: ProfileId
    event_kind: str
    declared_on: str
    sede_justificante: str | None = None
    note: str | None = None
    recorded_at: str


class M036DeclarationRowPayload(OutputSchema):
    """One recorded M036 declaration row surfaced by ``m036 list`` / ``m036 view``.

    Projects the persisted
    :class:`M036DeclarationResult`
    into a JSON-serialisable row, preserving every field (the content-address
    ``declaration_id``, the canonical ``event_kind``, the ``declared_on`` and
    ``recorded_at`` dates, and the optional ``sede_justificante`` / ``note``).
    """

    declaration_id: str
    bucket_id: BucketId
    profile_id: ProfileId
    event_kind: str
    declared_on: str
    sede_justificante: str | None = None
    note: str | None = None
    recorded_at: str


class M036DeclarationListResult(OutputSchema):
    """Listing returned by ``aeat app modelo m036 list``.

    Enumerates the active :obj:`BucketId` bucket's recorded M036 declarations.
    An empty ``declarations`` list is the clean "no declarations recorded yet"
    signal, not an error.
    """

    operation: str = "modelo.m036.list"
    bucket_id: BucketId
    declaration_count: int
    declarations: list[M036DeclarationRowPayload]


class M036DeclarationShowResult(OutputSchema):
    """Detail returned by ``aeat app modelo m036 view``."""

    operation: str = "modelo.m036.view"
    declaration_id: str
    bucket_id: BucketId
    profile_id: ProfileId
    event_kind: str
    declared_on: str
    sede_justificante: str | None = None
    note: str | None = None
    recorded_at: str


class ModeloReconciliationHistoryRowPayload(OutputSchema):
    """One past reconciliation row surfaced by ``modelo reconcile list``.

    Projects the typed
    :class:`ModeloReconciliationHistoryEntry`
    read back from the encrypted reconciliation-record store: the id of the
    ``MODELO_RECONCILED`` bucket event co-written with that record, the
    reconciled :obj:`WorkUnitId`, the evidence source kind and path, the
    verdict, the per-casilla diff count, the actor, and the reconciliation
    instant.
    """

    event_id: BucketEventId
    bucket_id: BucketId
    calculation_revision_id: CalculationRevisionId | None = None
    registry_snapshot_ref: RegistrySnapshotRef | None = None
    work_unit_id: WorkUnitId
    source_kind: ModeloReconciliationEvidenceKind
    source_path: str
    verdict: ModeloReconciliationVerdict
    diff_count: NonNegativeInt
    advisory_count: NonNegativeInt = 0
    diffs: tuple[ModeloReconciliationDiff, ...] = ()
    advisories: tuple[ModeloReconciliationAdvisory, ...] = ()
    actor: ModeloActorLabel
    reconciled_at: datetime


class ModeloReconciliationHistoryResult(OutputSchema):
    """Listing returned by ``aeat app modelo reconcile list``.

    One page of the active bucket's recorded reconciliations, newest recorded
    first (optionally narrowed to one :obj:`WorkUnitId`), with the cursor of the
    page after it and the total. An empty ``items`` list with a zero total is the
    clean "no reconciliations recorded yet" signal, not an error.
    """

    operation: str = "modelo.reconcile.list"
    bucket_id: BucketId
    work_unit_id: WorkUnitId | None = None
    items: list[ModeloReconciliationHistoryRowPayload]
    next_cursor: str | None = None
    total: NonNegativeInt


class IvaWalletCorrectResult(OutputSchema):
    """Confirmation returned by ``aeat app modelo iva-wallet correct``.

    Surfaces the corrected :class:`Period`, the taxpayer, the new opening
    carry-forward amount, the prior amount it replaced, the row's typed
    ``provenance``, and the operator reason recorded into the audit event.

    ``register_status`` reports the AEAT-printed register status and is
    therefore always ``None`` here: a correction is operator-declared, so
    AEAT printed nothing about it. It is emitted rather than omitted so the
    field means the same thing on every wallet payload that carries it.

    The mutation itself is owned by
    :func:`correct_iva_compensation_period_for_bucket`,
    which returns the corrected
    :class:`IvaCompensationPeriodState` and emits
    the ``MODELO_IVA_WALLET_CORRECTED`` audit event.
    """

    operation: str = "modelo.iva_wallet.correct"
    filing_year: int
    period: Period
    taxpayer_nif: str
    previous_amount: str
    amount: str
    provenance: IvaCompensationStateProvenance
    register_status: str | None = None
    reason: str
