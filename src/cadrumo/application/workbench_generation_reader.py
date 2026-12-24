"""Pure assembly of one installed-workbench projection generation.

The installed-session composition root owns secure readers and source
projectors.  It supplies the already-loaded, frontend-neutral inputs declared
here; this module joins those inputs into one immutable generation and derives
the Home and search projections through their existing application composers.

An absent reader result is deliberately not represented by an empty tuple or
an empty projection.  ``LOCKED``, ``NEVER_CAPTURED`` and ``UNAVAILABLE`` are
separate source outcomes and carry an explicit refusal.  The output contract
does not retain the source-input models, so raw source facts cannot cross this
assembly boundary accidentally.

Core types:
:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`,
:class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`,
:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`,
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from contextvars import copy_context
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from ..core.diagnostic_log import (
    DiagnosticValue,
    diagnostic_error_fields,
    diagnostic_event,
    diagnostic_phase,
    diagnostic_scope,
)
from ..core.errors.hierarchy import CadrumoError, InternalInvariantError
from ..core.hashing import content_hash_hex
from ..core.identifier_grammar import NamespacedId
from ..core.logging import get_logger
from ..core.time.clock import today_madrid
from ..core.time.utc import UtcInstant
from ..domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
    bucket_event_order_key,
)
from ..domain.buckets.protocols import BucketEventHistoryRepositoryProtocol
from ..domain.invoices.catalogue import InvoiceCatalogue
from ..domain.invoices.protocols import InvoiceCatalogueRepositoryProtocol
from ..domain.iva.refund_eligibility import RedemeEnrolmentState, redeme_enrolment_state
from ..domain.modelos.calculation_revision import (
    CalculationRevision,
    CalculationRevisionCatalogue,
)
from ..domain.modelos.filing_record import ModeloRecord, ModeloRecordCatalogue
from ..domain.modelos.protocols import (
    CalculationRevisionCatalogueRepositoryProtocol,
    ModeloRecordCatalogueRepositoryProtocol,
    VerificationReportCatalogueRepositoryProtocol,
)
from ..domain.modelos.verification_report import (
    VerificationReportCatalogue,
)
from ..domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue
from ..domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ..domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from ..domain.user_profile.values import UserProfileRecord
from .aeat_sync.workspace import AeatSyncWorkspaceProjectionError, AeatSyncWorkspaceProjectionV1
from .aggregation.m232_related_party_repository import (
    Modelo232RelatedPartyPersistenceError,
    Modelo232RelatedPartyReader,
)
from .calculations.verification_report_gate import require_verification_report_coordinates_current
from .invoices.source_resolver_ports import InvoiceSourceResolverPorts
from .ledger.workspace import (
    LedgerWorkspaceProjectionV1,
)
from .modelo.calculation_note_gate import NO_SOURCE_DISAGREEMENT_RESOLUTIONS, SourceDisagreementResolutions
from .modelo.credit_resolution import load_credit_resolutions
from .modelo.credit_resolution_repository import CreditResolutionReader
from .modelo.declaration_summary import declaration_summary
from .modelo.declaration_targets import DeclarationTarget, declaration_targets
from .modelo.declarations_list import DeclarationListInputs
from .modelo.declarations_portfolio import project_declarations_portfolio
from .modelo.declarations_workspace_contracts import (
    DeclarationResultCasillaReaderV1,
    DeclarationsLifecycleKind,
    DeclarationsSanitizedLifecycleFactV1,
    DeclarationsWorkspaceAvailability,
    DeclarationsWorkspaceDeclarationRefV1,
    DeclarationsWorkspaceProjectionError,
    DeclarationsWorkspaceProjectionV1,
    DeclarationsWorkspaceZone,
    DeclarationsWorkspaceZoneObservationV1,
)
from .modelo.reconciliation_records import ModeloReconciliationRecord
from .modelo.work_history_read import LIFECYCLE_KIND_BY_EVENT
from .modelo.workspace_models import (
    ModeloWorkspaceProjectionV1,
)
from .operations.registry import OperationPublicContractSetV1
from .overview.applicability_evidence import loaded_invoice_source_ports
from .overview.evidence import (
    AeatCalendarEvidenceSources,
    CalendarEvidenceProjection,
    CalendarEvidenceReadOutcome,
)
from .overview.home import HomeAccountSession, HomeAvailability, HomeProjectionInput, HomeZoneState
from .overview.payer_fact_answers import (
    PayerFactAnswerStore,
    RevisionedInvoiceCatalogue,
    StoredPayerFactAnswers,
    current_payer_fact_answers,
    refresh_payer_fact_answers,
)
from .persistence_errors import PersistenceDegradationError
from .user_profile.censal_observation import CensalObservation
from .user_profile.completeness import ACTIVITY_START_DATE_PATH, conditional_profile_missing_required
from .user_profile.profile_read_recorder import active_profile_read_recorder
from .user_profile.projections import declared_redeme_enrolment, record_to_path_values
from .workbench_capture_memory import DeclarationTargetsMemoKey, WorkbenchCalendarMemoKey, WorkbenchCaptureMemory
from .workbench_generation_calendar import (
    CalendarMemo,
    RevisionedCatalogueStore,
    WorkbenchCalendarInputs,
    declarations_observation,
    declared_tax_id,
    project_calendar_aeat_filing_evidence,
    read_workbench_calendar_inputs,
    unbound_calendar_aeat_evidence,
)
from .workbench_generation_contracts import (
    ProfileRecordReadRepositoryV1,
    WorkbenchGenerationInputsV1,
    WorkbenchGenerationSourceResultV1,
)
from .workbench_generation_home import (
    AGENDA_BEING_PREPARED,
    HomeLedgerCounts,
    StoredAnswerFigure,
    build_workbench_generation_inputs,
    build_workbench_home_source,
)

_LOGGER = get_logger(__name__)
# A refresh of the stored answers (payer facts and ledger readiness) waits this long after the last request, so a
# window's burst of reads after a write goes first.
_STORED_ANSWERS_REFRESH_QUIET_SECONDS: Final = 1.0
_CAPTURE_PHASE_EVENT: Final = "workbench_capture_phase"
_NO_PAYER_FACT_ANSWERS: Final = StoredPayerFactAnswers(
    logical_generation="", profile_digest="", invoice_revision="", years=MappingProxyType({})
)
"""What a calendar built while the payer-fact answers are being prepared reads: no answer, and no invoice resolved."""
_RELATED_PARTY_UNREADABLE: Final = "unreadable"
"""The Modelo 232 revision when the store cannot state one; a revision marker never takes this form."""
_AEAT_SYNC_READER_UNAVAILABLE: Final[str] = "workbench.aeat_sync.reader_unavailable"
_AEAT_SYNC_SNAPSHOT_PROJECTOR_UNAVAILABLE: Final[str] = "workbench.aeat_sync.snapshot_projector_unavailable"


if TYPE_CHECKING:
    from threading import Thread

    from ..domain.calculations.registry.authority import PinnedAuthorityOperation
    from .aggregation.ledger_filing_snapshot import FiledInvoiceReader, FiledRegisterReader
    from .ledger.action_ports import LedgerActionPorts

_FILING_HISTORY_KINDS: Final[frozenset[DeclarationsLifecycleKind]] = frozenset(
    {
        DeclarationsLifecycleKind.CREATED,
        DeclarationsLifecycleKind.RENAMED,
        DeclarationsLifecycleKind.CALCULATED,
        DeclarationsLifecycleKind.VERIFIED,
        DeclarationsLifecycleKind.VERIFICATION_REFUSED,
        DeclarationsLifecycleKind.FILED,
        DeclarationsLifecycleKind.RECONCILED,
        DeclarationsLifecycleKind.OBSERVATION_OVERRIDDEN,
        DeclarationsLifecycleKind.OBSERVATION_OVERRIDE_CLEARED,
    }
)
_LIFECYCLE_KIND_BY_EVENT: Final[Mapping[BucketEventType, DeclarationsLifecycleKind]] = {
    event: kind for event, kind in LIFECYCLE_KIND_BY_EVENT.items() if kind in _FILING_HISTORY_KINDS
}


"""The bucket events the profile's filing history reports, by the lifecycle meaning each carries.

The meaning of every event is the declaration history's; this history reports
the meanings above, and leaves exports, corrections, discards and the events
with no lifecycle meaning to each declaration's own history.
"""


def _capture_phase(phase: str) -> AbstractContextManager[dict[str, DiagnosticValue]]:
    """Record how long one step of a capture took, and what it counted."""
    return diagnostic_phase(_LOGGER, _CAPTURE_PHASE_EVENT, phase)


def _timed[ResultT](
    phase: str, read: Callable[[], ResultT], *, count: Callable[[ResultT], int | None] | None = None
) -> ResultT:
    """Run one capture step inside its phase record, counting the items it produced when asked."""
    with _capture_phase(phase) as measured:
        result = read()
        if count is not None:
            measured["item_count"] = count(result)
        return result


class _LedgerCataloguesOnDemand:
    """One capture's invoice catalogue, decoded on its first use and held for the rest of it.

    The ledger's rows are never held here: Home takes its counts from the
    store's plain tally and kept readiness outcomes, and the Ledger workspace
    reads one page and the rows its invoices concern.
    """

    def __init__(self, ports: LedgerActionPorts) -> None:
        self._ports = ports
        self._invoices: InvoiceCatalogue | None = None

    def invoices(self) -> InvoiceCatalogue:
        """Return the invoice catalogue, decoding it on the first call."""
        if self._invoices is None:
            self._invoices = _timed(
                "ledger_invoices",
                partial(self._ports.invoice_repository.load, operation=self._ports.operation),
                count=lambda catalogue: len(catalogue.invoices),
            )
        return self._invoices


@dataclass(frozen=True, slots=True)
class _HeldInvoiceSource:
    """The capture's invoice catalogue served to the calendar's invoice resolver, decoded only if it asks."""

    catalogues: _LedgerCataloguesOnDemand

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self.catalogues.invoices()


def _lifecycle_work_unit_id(
    event: BucketEvent,
    *,
    revisions: CalculationRevisionCatalogue,
    verification: VerificationReportCatalogue | None,
    filings: ModeloRecordCatalogue,
) -> str | None:
    """Resolve the declaration an event belongs to.

    An event about an observation has no declaration object of its own, so it
    names its work unit in the payload; every other event resolves through the
    object it references.
    """
    payload_work_unit_id = event.payload.get("work_unit_id")
    if payload_work_unit_id is not None and payload_work_unit_id:
        return payload_work_unit_id
    object_id = event.object_id
    if event.object_type is BucketEventObjectType.WORK_UNIT:
        return object_id
    if event.object_type is BucketEventObjectType.CALCULATION_REVISION:
        return _revision_event_work_unit_id(object_id, revisions)
    if event.object_type is BucketEventObjectType.VERIFICATION_REPORT:
        return _verification_event_work_unit_id(object_id, revisions, verification)
    if event.object_type is BucketEventObjectType.FILING_RECORD:
        return _filing_event_work_unit_id(object_id, filings)
    return None


def _revision_event_work_unit_id(object_id: str, revisions: CalculationRevisionCatalogue) -> str | None:
    revision = revisions.revisions.get(object_id)
    return None if revision is None else revision.work_unit_id


def _verification_event_work_unit_id(
    object_id: str,
    revisions: CalculationRevisionCatalogue,
    verification: VerificationReportCatalogue | None,
) -> str | None:
    report = None if verification is None else verification.get(object_id)
    if report is None:
        return None
    return _revision_event_work_unit_id(report.calculation_revision_id, revisions)


def _filing_event_work_unit_id(object_id: str, filings: ModeloRecordCatalogue) -> str | None:
    record = filings.records.get(object_id)
    return None if record is None else record.work_unit_id


def _declarations_lifecycle_facts(
    events: BucketEventHistoryCatalogue,
    *,
    work_units: WorkUnitCatalogue,
    revisions: CalculationRevisionCatalogue,
    verification: VerificationReportCatalogue | None,
    filings: ModeloRecordCatalogue,
) -> tuple[DeclarationsSanitizedLifecycleFactV1, ...]:
    """Project the persisted event log into the Declarations filing history.

    Only events whose declaration is still in the catalogue are reported: the
    workspace joins every fact to a live declaration address, and a fact for a
    work unit that is no longer there has no row to belong to.
    """
    known = {unit.work_unit_id for unit in work_units.values()}
    facts: list[DeclarationsSanitizedLifecycleFactV1] = []
    for event in sorted(events.events.values(), key=bucket_event_order_key):
        kind = _LIFECYCLE_KIND_BY_EVENT.get(event.event_type)
        if kind is None:
            continue
        work_unit_id = _lifecycle_work_unit_id(event, revisions=revisions, verification=verification, filings=filings)
        if work_unit_id is None or work_unit_id not in known:
            continue
        facts.append(
            DeclarationsSanitizedLifecycleFactV1(
                fact_id=event.event_id,
                work_unit_id=work_unit_id,
                occurred_at=event.occurred_at,
                kind=kind,
            )
        )
    return tuple(facts)


def _kept_declaration_targets(
    operation: PinnedAuthorityOperation, profile: UserProfileRecord, memory: WorkbenchCaptureMemory | None
) -> tuple[DeclarationTarget, ...] | None:
    """The session's declarations the profile may start, derived once per profile facts, registry and day.

    ``None`` without a session memory, or while a read records which profile
    facts it consults: that read derives them itself so each is recorded.
    """
    if memory is None or active_profile_read_recorder() is not None:
        return None
    key = DeclarationTargetsMemoKey(
        profile_content_digest=profile.content_digest, generation=operation.generation, today=today_madrid()
    )
    return memory.declaration_targets.reuse(key, lambda: declaration_targets(operation, profile=profile))


def _read_declarations_workspace(
    *,
    operation: PinnedAuthorityOperation,
    bucket_id: str,
    work_units: WorkUnitCatalogue,
    calculation_revisions: CalculationRevisionCatalogue,
    filing_records: ModeloRecordCatalogue,
    observed_at: UtcInstant,
    result_casilla_reader: DeclarationResultCasillaReaderV1 | None,
    lifecycle_facts: tuple[DeclarationsSanitizedLifecycleFactV1, ...] | None,
    profile: UserProfileRecord,
    memory: WorkbenchCaptureMemory | None,
) -> DeclarationsWorkspaceProjectionV1 | None:
    history_observation = (
        DeclarationsWorkspaceZoneObservationV1(
            zone=DeclarationsWorkspaceZone.FILING_HISTORY,
            availability=DeclarationsWorkspaceAvailability.UNAVAILABLE,
            reason_code="workbench.declarations.lifecycle_reader_unavailable",
        )
        if lifecycle_facts is None
        else declarations_observation(DeclarationsWorkspaceZone.FILING_HISTORY, observed_at)
    )
    try:
        return project_declarations_portfolio(
            operation=operation,
            bucket_id=bucket_id,
            work_units=work_units,
            calculation_revisions=calculation_revisions,
            filing_records=filing_records,
            lifecycle_facts=() if lifecycle_facts is None else lifecycle_facts,
            profile=profile,
            result_casilla_reader=result_casilla_reader,
            creation_targets=_kept_declaration_targets(operation, profile, memory),
            zone_observations=(
                declarations_observation(DeclarationsWorkspaceZone.DECLARATIONS, observed_at),
                declarations_observation(DeclarationsWorkspaceZone.CALCULATION_REVISIONS, observed_at),
                history_observation,
            ),
        )
    except DeclarationsWorkspaceProjectionError:
        return None


def _invoice_catalogue_revision(
    ledger_revision: tuple[str, str] | None,
    ledger_sources: _LedgerCataloguesOnDemand | None,
) -> str:
    """Name the invoice catalogue the calendar's ledger signals were derived from.

    The store's own revision when it states one, otherwise the digest of the
    catalogue itself; ``unbound`` when no invoice store is bound.
    """
    if ledger_revision is not None:
        return ledger_revision[1]
    if ledger_sources is None:
        return "unbound"
    return content_hash_hex(ledger_sources.invoices().model_dump(mode="json"))


class _StoredCatalogues(NamedTuple):
    """What the profile's stores held when a capture began, with the revision each stated."""

    record: UserProfileRecord
    work_units: WorkUnitCatalogue
    work_units_revision: str
    revisions: CalculationRevisionCatalogue
    calculations_revision: str
    filings: ModeloRecordCatalogue
    filings_revision: str
    verification: VerificationReportCatalogue | None
    bucket_events: BucketEventHistoryCatalogue | None


@dataclass(frozen=True, slots=True)
class NotificationCustodyCount:
    """How many notification documents a profile holds, with the stored rows that count was taken over.

    ``stored_keys`` is listed before the documents are counted, so a document
    stored in between shows as a changed key set when the count is checked.
    """

    count: int
    stored_keys: tuple[str, ...]


class NotificationCustodyCounter(Protocol):
    """Count a profile's notification documents once, then answer that count again cheaply."""

    def count(self) -> NotificationCustodyCount:
        """List the stored rows, then count the documents they hold."""
        ...

    def recount(self, prior: NotificationCustodyCount) -> int:
        """The count a full read would give now; ``prior``'s count when its rows are unchanged."""
        ...


class _CensusRead(NamedTuple):
    """The stored census observation, or that its capture history could not be read."""

    observation: CensalObservation | None
    unreadable: bool = False


class _AeatSyncSourceReads(NamedTuple):
    """What a generation read for AEAT Sync alone, rechecked unchanged with the declaration sources."""

    custody: NotificationCustodyCount | None
    census: _CensusRead

    @property
    def custody_count(self) -> int | None:
        return None if self.custody is None else self.custody.count


class _DeclarationSources(NamedTuple):
    """Captured declaration inputs retained through a surface's own currentness checks."""

    observed_at: UtcInstant
    catalogues: _StoredCatalogues
    declarations: DeclarationsWorkspaceProjectionV1 | None
    raw_values: dict[str, str]
    ledger_revision: tuple[str, str] | None
    ledger_sources: _LedgerCataloguesOnDemand | None
    """``None`` when no ledger is bound; otherwise each catalogue is decoded only when a read needs it."""
    aeat_projection: CalendarEvidenceProjection
    calendar_inputs: WorkbenchCalendarInputs
    related_party_revision: str


@dataclass(frozen=True, slots=True)
class SecureProfileWorkbenchGenerationReadDoorV1:
    """Read one generation from explicit secure profile repositories.

    Every repository is session-bound by the child composition root. The door
    loads each authority once, projects only safe application DTOs, and marks
    authorities lacking an installed-session reader as unavailable instead of
    manufacturing empty fixtures.
    """

    profile_id: str
    operation: PinnedAuthorityOperation
    profile_repository: ProfileRecordReadRepositoryV1
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol
    filing_repository: ModeloRecordCatalogueRepositoryProtocol
    clock: Callable[[], UtcInstant]
    account_session_reader: Callable[[], HomeAccountSession] | None = None
    """The live account session Home shows; a declarations-list read is composed without one."""
    transaction_repository: TransactionCatalogueRepositoryProtocol | None = None
    invoice_repository: InvoiceCatalogueRepositoryProtocol | None = None
    bucket_event_repository: BucketEventHistoryRepositoryProtocol | None = None
    verification_repository: VerificationReportCatalogueRepositoryProtocol | None = None
    related_party_records: Modelo232RelatedPartyReader | None = None
    """The stated Modelo 232 operations the calendar's related-party obligation fact is derived from.

    Unbound, that fact stays undeclared and Modelo 232 stays undecided, as in a read with no such store.
    """
    credit_resolution_reader: CreditResolutionReader | None = None
    """The profile's accepted source disagreements, so a declaration's row counts a covered one as the gate does.

    Unbound, no acceptance is honoured and every disagreement counts as a blocker, which is the stricter reading.
    """
    reconciliation_reader: Callable[[], tuple[ModeloReconciliationRecord, ...]] | None = None
    notification_custody_reader: NotificationCustodyCounter | None = None
    """Counts the notification documents this profile already holds locally.

    Unbound means this session did not read the store, which AEAT Sync reports
    as a composition gap -- distinct from a count of zero, which is a proven
    zero the operator can act on.
    """
    result_casilla_reader: DeclarationResultCasillaReaderV1 | None = None
    census_observation_reader: Callable[[], CensalObservation | None] | None = None
    """Names the casilla that settles one modelo revision, or nothing.

    Injected rather than resolved in the door, which holds repositories and no
    registry access. An unbound reader leaves every declaration's result
    unknown, which is the same honest absence a modelo with no declared
    settlement role produces -- not a zero.
    """
    operation_contracts: OperationPublicContractSetV1 | None = None
    modelo_projection_reader: Callable[[WorkUnit], ModeloWorkspaceProjectionV1] | None = None
    ledger_action_ports: LedgerActionPorts | None = None
    """Outer-composed ledger ports for this profile, when the ledger is bound."""
    filed_register_reader: Callable[[WorkUnitCatalogue], FiledRegisterReader] | None = None
    """Compares sealed revisions with the asset register; unbound, that comparison reads as unavailable."""
    filed_invoice_reader: Callable[[WorkUnitCatalogue], FiledInvoiceReader] | None = None
    """Compares sealed revisions with their invoices; unbound, that comparison reads as unavailable."""
    payer_fact_answers: PayerFactAnswerStore | None = None
    """The profile's stored ledger payer-fact answers; unbound, the calendar resolves the invoices on every read."""
    store_closed: Callable[[BaseException], bool] | None = None
    """Says whether a failure met the profile's store with its key no longer held in this process.

    A session's key is released before its reads end, so a background refresh
    meeting this has seen its session end and stops without reporting a
    failure. Unbound, every failure a refresh meets is reported as one.
    """
    capture_memory: WorkbenchCaptureMemory | None = None
    calendar_aeat_reader: Callable[[], CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources]] | None = None
    """The session's reusable capture work; every capture recomputes everything without one."""
    """An absent reader below is a composition fact, not a data fact.

    A host that did not bind a ledger store or an operation contract set
    cannot observe those authorities, and the generation says so with an
    explicit refusal rather than publishing an empty workspace that would be
    indistinguishable from a profile holding nothing.
    """

    def read_workbench_generation_inputs(self) -> WorkbenchGenerationInputsV1:
        """Capture secure local facts once and build installed projections."""
        with diagnostic_scope(), _capture_phase("generation_inputs"):
            return self._capture_generation_inputs()

    def _capture_generation_inputs(self) -> WorkbenchGenerationInputsV1:
        account_session_reader = self.account_session_reader
        if account_session_reader is None:
            raise InternalInvariantError("a workbench generation needs the live account session")
        _timed("account_session", account_session_reader)
        capture = self._capture_declaration_sources()
        aeat_sync_reads = _AeatSyncSourceReads(
            custody=_timed("custody_count", self._load_custody_count),
            census=_timed("census_observation", self._load_census),
        )
        ledger_ports = self.ledger_action_ports
        ledger_sources = None if capture.ledger_sources is None else capture.ledger_sources.invoices()
        ledger = (
            None
            if ledger_ports is None
            else _timed(
                "ledger_workspace",
                lambda: self._read_ledger(
                    capture.catalogues.revisions.revisions,
                    capture.catalogues.work_units,
                    sources=ledger_sources,
                    ports=ledger_ports,
                ),
            )
        )
        ledger_to_fix = (
            None
            if ledger_ports is None or capture.ledger_sources is None
            else _timed(
                "ledger_readiness",
                lambda: self._read_ledger_to_fix(
                    capture.ledger_sources, ports=ledger_ports, sources_revision=capture.ledger_revision
                ),
            )
        )
        modelo = _timed(
            "modelo_workspaces",
            lambda: self._read_modelo(capture.catalogues.work_units),
            count=lambda projections: None if projections is None else len(projections),
        )
        aeat_sync, aeat_sync_refusal = _timed(
            "aeat_sync_workspace",
            lambda: self._read_aeat_sync(
                declared_tax_id(capture.raw_values),
                observed_at=capture.observed_at,
                filings=tuple(capture.catalogues.filings.records.values()),
                custody_count=aeat_sync_reads.custody_count,
                censo_values=capture.raw_values,
                census_observation=aeat_sync_reads.census.observation,
                census_unreadable=aeat_sync_reads.census.unreadable,
                filed_evidence=capture.aeat_projection,
            ),
        )
        account_session = _timed("account_session", account_session_reader)
        if not self._capture_is_unchanged(
            record=capture.catalogues.record,
            work_units_revision=capture.catalogues.work_units_revision,
            calculations_revision=capture.catalogues.calculations_revision,
            filings_revision=capture.catalogues.filings_revision,
            ledger_revision=capture.ledger_revision,
            ledger_sources=capture.ledger_sources,
            related_party_revision=capture.related_party_revision,
            verification=capture.catalogues.verification,
            bucket_events=capture.catalogues.bucket_events,
            aeat_sync_reads=aeat_sync_reads,
        ):
            raise InternalInvariantError("secure workbench generation changed during capture")
        return _timed(
            "generation_assembly",
            lambda: build_workbench_generation_inputs(
                observed_at=capture.observed_at,
                account_session=account_session,
                calendar_inputs=capture.calendar_inputs,
                ledger=ledger,
                ledger_to_fix=ledger_to_fix,
                declarations=capture.declarations,
                aeat_sync=aeat_sync,
                aeat_sync_refusal=aeat_sync_refusal,
                modelo=modelo,
                work_units=capture.catalogues.work_units,
                verification=capture.catalogues.verification,
            ),
        )

    def read_home_source(self) -> WorkbenchGenerationSourceResultV1[HomeProjectionInput]:
        """Capture only what Home shows, from the same sources and checks as a generation's Home.

        Home is the generation's Home zone: the same declaration rows, agenda,
        ledger counts, readiness count and actions. It reads none of what only
        the other surfaces show -- the Ledger workspace rows, the Modelo
        workspaces, AEAT Sync, its custody count and census. Its ledger counts
        come from the stores' plain tally and kept readiness outcomes, and a
        catalogue is decoded only when one of those, or the calendar's stored
        answers, cannot answer.
        """
        with diagnostic_scope(), _capture_phase("home_inputs"):
            return self._capture_home_source()

    def _capture_home_source(self) -> WorkbenchGenerationSourceResultV1[HomeProjectionInput]:
        account_session_reader = self.account_session_reader
        if account_session_reader is None:
            raise InternalInvariantError("a Home read needs the live account session")
        _timed("account_session", account_session_reader)
        capture = self._capture_declaration_sources(prepare_in_background=True)
        ledger_ports = self.ledger_action_ports
        sources = capture.ledger_sources
        ledger = (
            None
            if ledger_ports is None or sources is None
            else _timed(
                "ledger_counts",
                lambda: self._read_home_ledger_counts(
                    sources, ports=ledger_ports, events=capture.catalogues.bucket_events
                ),
            )
        )
        ledger_to_fix = (
            None
            if ledger_ports is None or sources is None
            else _timed(
                "ledger_readiness",
                lambda: self._read_ledger_to_fix(
                    sources,
                    ports=ledger_ports,
                    sources_revision=capture.ledger_revision,
                    prepare_in_background=True,
                ),
            )
        )
        account_session = _timed("account_session", account_session_reader)
        if not self._capture_is_unchanged(
            record=capture.catalogues.record,
            work_units_revision=capture.catalogues.work_units_revision,
            calculations_revision=capture.catalogues.calculations_revision,
            filings_revision=capture.catalogues.filings_revision,
            ledger_revision=capture.ledger_revision,
            ledger_sources=capture.ledger_sources,
            related_party_revision=capture.related_party_revision,
            verification=capture.catalogues.verification,
            bucket_events=capture.catalogues.bucket_events,
            aeat_sync_reads=None,
        ):
            raise InternalInvariantError("secure Home read changed during capture")
        return _timed(
            "home_assembly",
            lambda: build_workbench_home_source(
                observed_at=capture.observed_at,
                account_session=account_session,
                calendar_inputs=capture.calendar_inputs,
                ledger=ledger,
                ledger_to_fix=ledger_to_fix,
                declarations=capture.declarations,
                work_units=capture.catalogues.work_units,
                verification=capture.catalogues.verification,
            ),
        )

    def _read_home_ledger_counts(
        self,
        catalogues: _LedgerCataloguesOnDemand,
        *,
        ports: LedgerActionPorts,
        events: BucketEventHistoryCatalogue | None,
    ) -> HomeLedgerCounts:
        """Count what Home shows of the ledger, as the Ledger workspace counts it.

        Entries are every stored movement; to classify are the active ones the
        review still has pending. Both come from the store's plain state tally;
        only while that tally is incomplete, or when no tally reader is bound,
        is the catalogue decoded to count them. Documents to review are
        the evidence queue, ``None`` when the ledger cannot measure it.
        ``events`` is the event log the capture read, read here when no host
        bound it to the capture.
        """
        from .ledger.state_counts import read_ledger_entry_counts
        from .ledger.workspace_reader import ledger_evidence_pending_review

        tally_reader = ports.state_tally_reader
        counted = None if tally_reader is None else read_ledger_entry_counts(tally_reader, operation=self.operation)
        if counted is None:
            raise InternalInvariantError("Home's ledger counts need the ledger's plain tally")
        return HomeLedgerCounts(
            entries=counted.entries,
            to_classify=counted.to_classify,
            documents_to_review=ledger_evidence_pending_review(
                bucket_id=self.profile_id,
                ports=ports,
                events=ports.bucket_event_repository.load() if events is None else events,
            ),
        )

    def read_declaration_list_inputs(self) -> DeclarationListInputs:
        """Capture only what the declarations list joins: the local declarations and the legal calendar.

        It reads the same repositories, through the same projections, as a
        generation does, and is checked unchanged across the capture the same
        way, without the account session only Home needs. The notification
        custody count and the census observation feed only AEAT Sync, so the
        list neither reads nor rechecks them: the census is found by scanning
        every operation the profile's journal holds.
        """
        with diagnostic_scope(), _capture_phase("declaration_list_inputs"):
            return self._capture_declaration_list_inputs()

    def _capture_declaration_list_inputs(self) -> DeclarationListInputs:
        capture = self._capture_declaration_sources()
        if not self._capture_is_unchanged(
            record=capture.catalogues.record,
            work_units_revision=capture.catalogues.work_units_revision,
            calculations_revision=capture.catalogues.calculations_revision,
            filings_revision=capture.catalogues.filings_revision,
            ledger_revision=capture.ledger_revision,
            ledger_sources=capture.ledger_sources,
            related_party_revision=capture.related_party_revision,
            verification=capture.catalogues.verification,
            bucket_events=capture.catalogues.bucket_events,
            aeat_sync_reads=None,
        ):
            raise InternalInvariantError("secure declarations list changed during capture")
        return DeclarationListInputs(
            workspace=capture.declarations,
            calendar=capture.calendar_inputs.declarations_calendar,
            activity_start_unanswered=ACTIVITY_START_DATE_PATH
            in conditional_profile_missing_required(
                record_to_path_values(capture.catalogues.record), authority=self.operation
            ),
        )

    def _capture_declaration_sources(self, *, prepare_in_background: bool = False) -> _DeclarationSources:
        """Read the ordered local declaration and calendar inputs once for either surface.

        With ``prepare_in_background``, a stored answer that is not current is
        not computed here while the session's background refresh can store it:
        the agenda then says it is being prepared.
        """
        observed_at = self.clock()
        as_of = observed_at.astimezone(ZoneInfo("Europe/Madrid")).date()
        catalogues = self._load_stored_catalogues()
        (
            record,
            work_units,
            work_units_revision,
            revisions,
            _calculations_revision,
            filings,
            filings_revision,
            verification,
            bucket_events,
        ) = catalogues
        raw_values = record_to_path_values(record)
        declarations = self._read_declarations_projection(
            work_units=work_units,
            revisions=revisions,
            verification=verification,
            filings=filings,
            bucket_events=bucket_events,
            observed_at=observed_at,
            profile=record,
            redeme=redeme_enrolment_state(declared_redeme_enrolment(raw_values)),
        )
        # The ledger is read before the calendar: its invoices answer the
        # ledger-derived obligation signals the calendar decides on.
        ledger_revision = _timed("ledger_revision", self._ledger_revision)
        ports = self.ledger_action_ports
        ledger_sources = None if ports is None else _LedgerCataloguesOnDemand(ports)
        if ledger_sources is not None and ledger_revision is None:
            # Without store revisions the decoded invoices are the capture's identity, read here at its start.
            ledger_sources.invoices()
        self._keep_stored_answers_refresh()
        related_party_revision = _timed("related_party_revision", self._related_party_revision)
        aeat_evidence, aeat_projection = _timed(
            "calendar_aeat_evidence", lambda: self._read_calendar_aeat_evidence(raw_values)
        )
        calendar_inputs = self._read_calendar_inputs(
            record=record,
            raw_values=raw_values,
            aeat_evidence=aeat_evidence,
            aeat_projection=aeat_projection,
            as_of=as_of,
            work_units=work_units,
            filings=filings,
            observed_at=observed_at,
            operation=self.operation,
            work_units_revision=work_units_revision,
            filings_revision=filings_revision,
            ledger_revision=ledger_revision,
            ledger_sources=ledger_sources,
            related_party_revision=related_party_revision,
            prepare_in_background=prepare_in_background,
        )
        return _DeclarationSources(
            observed_at=observed_at,
            catalogues=catalogues,
            declarations=declarations,
            raw_values=raw_values,
            ledger_revision=ledger_revision,
            ledger_sources=ledger_sources,
            aeat_projection=aeat_projection,
            calendar_inputs=calendar_inputs,
            related_party_revision=related_party_revision,
        )

    def _read_declarations_projection(
        self,
        *,
        work_units: WorkUnitCatalogue,
        revisions: CalculationRevisionCatalogue,
        verification: VerificationReportCatalogue | None,
        filings: ModeloRecordCatalogue,
        bucket_events: BucketEventHistoryCatalogue | None,
        observed_at: UtcInstant,
        profile: UserProfileRecord,
        redeme: RedemeEnrolmentState = RedemeEnrolmentState.UNSTATED,
    ) -> DeclarationsWorkspaceProjectionV1 | None:
        lifecycle_facts = (
            None
            if bucket_events is None
            else _timed(
                "lifecycle_facts",
                lambda: _declarations_lifecycle_facts(
                    bucket_events,
                    work_units=work_units,
                    revisions=revisions,
                    verification=verification,
                    filings=filings,
                ),
                count=len,
            )
        )
        declarations = _timed(
            "declarations_portfolio",
            lambda: _read_declarations_workspace(
                operation=self.operation,
                bucket_id=self.profile_id,
                work_units=work_units,
                calculation_revisions=revisions,
                filing_records=filings,
                observed_at=observed_at,
                result_casilla_reader=self.result_casilla_reader,
                lifecycle_facts=lifecycle_facts,
                profile=profile,
                memory=self.capture_memory,
            ),
            count=lambda workspace: None if workspace is None else len(workspace.declarations),
        )
        if declarations is None:
            return None
        current_ids = {unit.current_calculation_revision_id for unit in work_units.values()}
        current_revisions = {key: revisions.revisions[key] for key in revisions.revisions if key in current_ids}
        with _capture_phase("declaration_summaries") as measured:
            measured["item_count"] = len(declarations.declarations)
            return declarations.model_copy(
                update={
                    "declarations": tuple(
                        ref.model_copy(
                            update={
                                "summary": ref.summary
                                or declaration_summary(
                                    ref,
                                    revisions=current_revisions,
                                    verification=verification,
                                    operation=self.operation,
                                    resolutions=self._resolutions_of(ref),
                                    redeme=redeme,
                                )
                            }
                        )
                        for ref in declarations.declarations
                    )
                }
            )

    def _read_calendar_aeat_evidence(
        self, raw_values: Mapping[str, str]
    ) -> tuple[CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources], CalendarEvidenceProjection]:
        """Read stored AEAT filing captures once for the calendar and AEAT Sync.

        Both surfaces project the same retained observations through one
        evidence join, scoped to the profile's declared tax identity.
        """
        aeat_evidence = (
            unbound_calendar_aeat_evidence()
            if self.calendar_aeat_reader is None or declared_tax_id(raw_values) is None
            else self.calendar_aeat_reader()
        )
        aeat_projection = project_calendar_aeat_filing_evidence(
            aeat_evidence, expected_tax_id=declared_tax_id(raw_values)
        )
        return aeat_evidence, aeat_projection

    def _read_calendar_inputs(
        self,
        *,
        record: UserProfileRecord,
        raw_values: Mapping[str, str],
        aeat_evidence: CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources],
        aeat_projection: CalendarEvidenceProjection,
        as_of: date,
        work_units: WorkUnitCatalogue,
        filings: ModeloRecordCatalogue,
        observed_at: UtcInstant,
        operation: PinnedAuthorityOperation,
        work_units_revision: str,
        filings_revision: str,
        ledger_revision: tuple[str, str] | None,
        ledger_sources: _LedgerCataloguesOnDemand | None,
        related_party_revision: str,
        prepare_in_background: bool = False,
    ) -> WorkbenchCalendarInputs:
        # Records whose revision cannot be stated are neither trusted nor remembered: the
        # calendar is built without them, so Modelo 232 stays undecided, and nothing is reused.
        records_readable = related_party_revision != _RELATED_PARTY_UNREADABLE
        with _capture_phase("calendar_memo_key"):
            key = WorkbenchCalendarMemoKey(
                profile_content_digest=record.content_digest,
                work_units_revision=work_units_revision,
                filings_revision=filings_revision,
                as_of=as_of,
                generation=operation.generation,
                aeat_evidence_revision=content_hash_hex(
                    {
                        "state": aeat_evidence.state.model_dump(mode="json"),
                        "evidence": [row.model_dump(mode="json") for row in aeat_projection.evidence],
                    }
                ),
                invoice_catalogue_revision=_invoice_catalogue_revision(ledger_revision, ledger_sources),
                related_party_revision=related_party_revision,
            )
        memory = self.capture_memory if records_readable else None
        payer_facts = self._current_payer_fact_answers(record=record, ledger_revision=ledger_revision)
        preparing = (
            prepare_in_background
            and payer_facts is None
            and self._payer_fact_answers_refreshable(ledger_revision)
            and self._prepares_in_background()
            and (memory is None or memory.calendar.kept_key() != key)
        )
        if preparing:
            # The agenda waits for the answers the session's refresh is storing; the calendar built meanwhile
            # decodes no invoice, is never kept, and Home shows none of its dates.
            _LOGGER.info("Home agenda being prepared: the stored payer-fact answers are not current yet")
            memory, payer_facts = None, _NO_PAYER_FACT_ANSWERS
        memo = CalendarMemo(memory=memory, key=key)
        inputs = _timed(
            "calendar_inputs",
            lambda: read_workbench_calendar_inputs(
                record=record,
                raw_values=raw_values,
                as_of=as_of,
                work_units=work_units,
                filings=filings,
                observed_at=observed_at,
                operation=operation,
                aeat_evidence=aeat_evidence,
                invoice_source_ports=(
                    loaded_invoice_source_ports(None)
                    if ledger_sources is None
                    else InvoiceSourceResolverPorts(catalogue_reader=_HeldInvoiceSource(ledger_sources))
                ),
                memo=memo,
                related_party_records=self.related_party_records if records_readable else None,
                stored_payer_fact_answers=payer_facts,
            ),
        )
        if not preparing or inputs.agenda_refusal is not None:
            return inputs
        return replace(
            inputs,
            agenda_refusal=HomeZoneState(
                availability=HomeAvailability.BEING_PREPARED, reason_code=AGENDA_BEING_PREPARED
            ),
        )

    def _payer_fact_answers_refreshable(self, ledger_revision: tuple[str, str] | None) -> bool:
        """Whether the session's refresh can store payer-fact answers this read could serve."""
        ports = self.ledger_action_ports
        return (
            self.payer_fact_answers is not None
            and ports is not None
            and ledger_revision is not None
            and isinstance(ports.invoice_repository, RevisionedInvoiceCatalogue)
        )

    def _prepares_in_background(self) -> bool:
        """Whether this session keeps a background refresh that brings the stored answers up to date."""
        memory = self.capture_memory
        return memory is not None and memory.keeps_stored_answers_refresh()

    def _current_payer_fact_answers(
        self, *, record: UserProfileRecord, ledger_revision: tuple[str, str] | None
    ) -> StoredPayerFactAnswers | None:
        """Return the stored ledger payer-fact answers when they are current for this read, asking for a refresh if not.

        Without a revision for the invoices the read cannot tell whether stored
        answers match them, so it resolves the invoices as before.
        """
        store = self.payer_fact_answers
        ports = self.ledger_action_ports
        if store is None or ports is None or ledger_revision is None:
            return None
        memory = self.capture_memory
        current = _timed(
            "payer_fact_answers",
            lambda: current_payer_fact_answers(
                store, operation=self.operation, record=record, invoice_revision=ledger_revision[1]
            ),
        )
        if current is None and memory is not None:
            memory.refresh_stored_answers()
        return current

    def _keep_stored_answers_refresh(self) -> None:
        """Keep in the session's memory how to bring every stored answer this read can serve up to date."""
        memory = self.capture_memory
        if memory is None or self.ledger_action_ports is None:
            return
        # The refresh runs in this read's context, so it reads the same profile's settings and storage.
        context = copy_context()
        memory.keep_stored_answers_refresh(lambda: context.run(self._refresh_stored_answers, memory))

    def start_stored_answers_refresh(self) -> Thread | None:
        """Bring every stored answer a Home read serves up to date in the background, as at sign-in.

        It is the same refresh a settled write starts, kept in the session's
        memory for the writes and reads that follow. Returns the started
        thread, or ``None`` when one already runs or no memory or ledger is
        bound.
        """
        memory = self.capture_memory
        if memory is None or self.ledger_action_ports is None:
            return None
        self._keep_stored_answers_refresh()
        return memory.refresh_stored_answers()

    def _refresh_stored_answers(self, memory: WorkbenchCaptureMemory) -> bool:
        """Bring the payer-fact answers and the kept readiness outcomes up to date; whether any was stored."""
        store = self.payer_fact_answers
        ports = self.ledger_action_ports
        stored = False
        try:
            if (
                store is not None
                and ports is not None
                and isinstance(ports.invoice_repository, RevisionedInvoiceCatalogue)
            ):
                stored = self._refresh_payer_fact_answers(store, ports.invoice_repository, memory)
            stored = self._refresh_kept_readiness(memory) or stored
            # No read serves a row month by itself, so preparing them stores nothing a read is told of.
            self._prepare_kept_row_months(memory)
        except Exception as error:
            if not self._store_closed(error):
                raise
            # The session ended under the refresh; what it left is the next session's to bring up to date.
            diagnostic_event(_LOGGER, "stored_answers_refresh_ended", fields=diagnostic_error_fields(error))
        return stored

    def _store_closed(self, error: BaseException) -> bool:
        return self.store_closed is not None and self.store_closed(error)

    def _prepare_kept_row_months(self, memory: WorkbenchCaptureMemory) -> None:
        """Keep ahead of its calculation the row months each declaration's period reads, newest period first.

        A calculation derives what a month's rows yield whenever the month is
        not kept current, which is every month after a start under a new
        authority. Preparing them here, a month at a time and only while no
        request is being served, leaves the first calculation nothing to
        derive. A calculation issued meanwhile is served as ever: it finds the
        months kept so far and derives the rest itself.
        """
        from ..core.aggregation import BindingSourceKind
        from ..core.period import Period, StandardPeriodCode
        from .aggregation.iva_row_months import prepare_iva_row_months
        from .ledger.preflight import HomeOfficeRatioScreen
        from .ledger.preflight_row_months import prepare_preflight_row_months
        from .modelo.calculate_input import revision_for_work_unit

        ports = self.ledger_action_ports
        if ports is None:
            return

        def going_on() -> bool:
            return memory.yield_to_requests(unless=lambda: False, quiet_for=_STORED_ANSWERS_REFRESH_QUIET_SECONDS)

        rows = ports.transaction_repository
        try:
            units = sorted(
                (unit for unit in self.work_unit_repository.load().values() if unit.period.has_date_span()),
                key=lambda unit: (unit.period.end_date, unit.period.start_date),
                reverse=True,
            )
            prepared: set[tuple[str, Period]] = set()
            for unit in units:
                wanted = [("preflight", unit.period)]
                bindings = revision_for_work_unit(unit, operation=self.operation).bindings
                if any(binding.source is BindingSourceKind.LEDGER_IVA_AGGREGATION for binding in bindings):
                    year = Period.from_year_and_code(unit.period.filing_year, StandardPeriodCode.ANNUAL.value)
                    wanted += [("iva", unit.period), ("iva", year)]
                for kind, period in wanted:
                    if (kind, period) in prepared:
                        continue
                    prepared.add((kind, period))
                    went_through = (
                        prepare_iva_row_months(rows, period, operation=self.operation, going_on=going_on)
                        if kind == "iva"
                        else prepare_preflight_row_months(
                            rows,
                            period,
                            home_office=HomeOfficeRatioScreen(self.operation),
                            operation=self.operation,
                            going_on=going_on,
                        )
                    )
                    if not went_through:
                        return
        except Exception as error:
            if self._store_closed(error):
                raise
            # The calculation that reads a month derives it itself and reports any failure there.
            diagnostic_event(_LOGGER, "kept_row_months_preparation_failed", fields=diagnostic_error_fields(error))

    def _refresh_kept_readiness(self, memory: WorkbenchCaptureMemory) -> bool:
        """Check the readiness periods a write reached or none kept yet, deferring to the requests being served.

        Every year the ledger holds movements in is covered, so the first
        refresh of a session also keeps what a profile never had kept.
        """
        from ..domain.calculations.registry.governed_fact_scope import validating_governed_facts
        from .ledger.preflight import preflight_ledger_tax_readiness
        from .ledger.readiness_outcomes import refresh_kept_readiness
        from .ledger.whole_ledger_readiness import tallied_readiness_periods

        ports = self.ledger_action_ports
        if ports is None or ports.readiness_store is None:
            return False

        def going_on() -> bool:
            return memory.yield_to_requests(unless=lambda: False, quiet_for=_STORED_ANSWERS_REFRESH_QUIET_SECONDS)

        try:
            with validating_governed_facts(self.operation):
                return bool(
                    refresh_kept_readiness(
                        ports.readiness_store,
                        bucket_id=self.profile_id,
                        operation=self.operation,
                        check=lambda period: preflight_ledger_tax_readiness(
                            bucket_id=self.profile_id,
                            period=period,
                            transaction_repository=ports.transaction_repository,
                            usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
                            invoice_reader=ports.invoice_repository,
                            operation=self.operation,
                        ),
                        going_on=going_on,
                        also=tallied_readiness_periods(ports, operation=self.operation) or (),
                    )
                )
        except Exception as error:
            if self._store_closed(error):
                raise
            # The next readiness read checks its period itself and reports any failure there.
            diagnostic_event(_LOGGER, "ledger_readiness_refresh_failed", fields=diagnostic_error_fields(error))
            memory.note_stored_answers_refresh_failed()
            return False

    def _refresh_payer_fact_answers(
        self, store: PayerFactAnswerStore, invoices: RevisionedInvoiceCatalogue, memory: WorkbenchCaptureMemory
    ) -> bool:
        """Store the ledger payer-fact answers for the current state, deferring to the requests being served."""
        from ..domain.calculations.registry.governed_fact_scope import validating_governed_facts

        def going_on() -> bool:
            return memory.yield_to_requests(unless=lambda: False, quiet_for=_STORED_ANSWERS_REFRESH_QUIET_SECONDS)

        try:
            with validating_governed_facts(self.operation):
                return refresh_payer_fact_answers(
                    store=store,
                    invoices=invoices,
                    load_record=lambda: self.profile_repository.load(self.profile_id),
                    operation=self.operation,
                    going_on=going_on,
                )
        except Exception as error:
            if self._store_closed(error):
                raise
            # The next read resolves the invoices itself and reports any failure there.
            diagnostic_event(_LOGGER, "payer_fact_answers_refresh_failed", fields=diagnostic_error_fields(error))
            memory.note_stored_answers_refresh_failed()
            return False

    def _capture_is_unchanged(
        self,
        *,
        record: UserProfileRecord,
        work_units_revision: str,
        calculations_revision: str,
        filings_revision: str,
        ledger_revision: tuple[str, str] | None,
        ledger_sources: _LedgerCataloguesOnDemand | None,
        related_party_revision: str,
        verification: VerificationReportCatalogue | None,
        bucket_events: BucketEventHistoryCatalogue | None,
        aeat_sync_reads: _AeatSyncSourceReads | None,
    ) -> bool:
        """Re-read every source the capture used and say whether each still equals what it read.

        ``aeat_sync_reads`` is what a generation read for AEAT Sync alone;
        ``None`` for a capture that read neither of them. Neither is read whole
        again: each reader answers what a full read would give now from the
        rows or journal records that could have changed it.
        """
        with _capture_phase("recheck"):
            final_record = _timed("recheck_profile_record", lambda: self.profile_repository.load(self.profile_id))
            _, final_work_units_revision = _timed("recheck_work_units", self.work_unit_repository.load_revisioned)
            _, final_calculations_revision = _timed(
                "recheck_calculation_revisions",
                lambda: self.calculation_repository.load_revisioned(operation=self.operation),
            )
            _, final_filings_revision = _timed(
                "recheck_filings", lambda: self.filing_repository.load_revisioned(operation=self.operation)
            )
            return (
                final_record.content_digest == record.content_digest
                and final_work_units_revision == work_units_revision
                and final_calculations_revision == calculations_revision
                and final_filings_revision == filings_revision
                and self._ledger_and_report_sources_are_unchanged(
                    ledger_revision=ledger_revision,
                    ledger_sources=ledger_sources,
                    related_party_revision=related_party_revision,
                    verification=verification,
                    bucket_events=bucket_events,
                )
                and self._aeat_sync_reads_are_unchanged(aeat_sync_reads)
            )

    def _ledger_and_report_sources_are_unchanged(
        self,
        *,
        ledger_revision: tuple[str, str] | None,
        ledger_sources: _LedgerCataloguesOnDemand | None,
        related_party_revision: str,
        verification: VerificationReportCatalogue | None,
        bucket_events: BucketEventHistoryCatalogue | None,
    ) -> bool:
        """Say whether the ledger, related-party statements, verification reports and bucket events still match."""
        return (
            _timed("recheck_ledger", lambda: self._ledger_is_unchanged(ledger_revision, ledger_sources))
            and _timed("recheck_related_party", self._related_party_revision) == related_party_revision
            and _timed("recheck_verification_reports", self._load_verification_reports) == verification
            and _timed("recheck_bucket_events", self._load_bucket_events) == bucket_events
        )

    def _aeat_sync_reads_are_unchanged(self, aeat_sync_reads: _AeatSyncSourceReads | None) -> bool:
        """Say whether the custody count and census observation a generation read for AEAT Sync still match."""
        return aeat_sync_reads is None or (
            _timed("recheck_custody_count", lambda: self._recount_custody(aeat_sync_reads.custody))
            == aeat_sync_reads.custody_count
            and _timed("recheck_census_observation", self._load_census) == aeat_sync_reads.census
        )

    def _load_stored_catalogues(self) -> _StoredCatalogues:
        """Read the profile record and every catalogue a capture joins, each as its own timed phase."""
        record = _timed("profile_record", lambda: self.profile_repository.load(self.profile_id))
        work_units, work_units_revision = _timed(
            "work_units", self.work_unit_repository.load_revisioned, count=lambda loaded: len(loaded[0].work_units)
        )
        revisions, calculations_revision = _timed(
            "calculation_revisions",
            lambda: self.calculation_repository.load_revisioned(operation=self.operation),
            count=lambda loaded: len(loaded[0].revisions),
        )
        filings, filings_revision = _timed(
            "filings",
            lambda: self.filing_repository.load_revisioned(operation=self.operation),
            count=lambda loaded: len(loaded[0].records),
        )
        verification = _timed(
            "verification_reports",
            self._load_verification_reports,
            count=lambda reports: None if reports is None else len(reports.reports),
        )
        bucket_events = _timed(
            "bucket_events",
            self._load_bucket_events,
            count=lambda events: None if events is None else len(events.events),
        )
        return _StoredCatalogues(
            record,
            work_units,
            work_units_revision,
            revisions,
            calculations_revision,
            filings,
            filings_revision,
            verification,
            bucket_events,
        )

    def _resolutions_of(self, declaration: DeclarationsWorkspaceDeclarationRefV1) -> SourceDisagreementResolutions:
        """The acceptances of one declaration's disagreements; none honoured when no reader is bound or it fails."""
        if self.credit_resolution_reader is None:
            return NO_SOURCE_DISAGREEMENT_RESOLUTIONS
        return load_credit_resolutions(
            self.credit_resolution_reader,
            modelo=str(declaration.modelo),
            filing_year=declaration.filing_year,
            period=declaration.period.registry_token,
        ).resolutions

    def _load_bucket_events(self) -> BucketEventHistoryCatalogue | None:
        """Read the bucket event log, or nothing when no host bound one."""
        return None if self.bucket_event_repository is None else self.bucket_event_repository.load()

    def _load_census(self) -> _CensusRead:
        """Read the stored census observation, or nothing when no host bound a reader.

        An unreadable capture history leaves only AEAT Sync's census source
        unavailable: one stored record never refuses the whole generation.
        """
        if self.census_observation_reader is None:
            return _CensusRead(observation=None)
        try:
            return _CensusRead(observation=self.census_observation_reader())
        except PersistenceDegradationError as error:
            _LOGGER.warning("stored census left unavailable: %s", error)
            return _CensusRead(observation=None, unreadable=True)

    def _ledger_revision(self) -> tuple[str, str] | None:
        """State both ledger stores' revisions without decrypting them, when both can.

        Read before the catalogues themselves, so a write landing between the
        two reads shows up as a changed revision at the close of the capture.
        ``None`` means a store cannot state one, and the close compares the
        decoded catalogues instead.
        """
        ports = self.ledger_action_ports
        if ports is None:
            return None
        transactions, invoices = ports.transaction_repository, ports.invoice_repository
        if not isinstance(transactions, RevisionedCatalogueStore) or not isinstance(invoices, RevisionedCatalogueStore):
            return None
        transaction_revision, invoice_revision = transactions.load_revision(), invoices.load_revision()
        if transaction_revision is None or invoice_revision is None:
            return None
        return transaction_revision, invoice_revision

    def _related_party_revision(self) -> str:
        """Name the stated Modelo 232 records the calendar was derived from.

        ``unbound`` when no store is bound; ``unreadable`` when the store cannot
        state a revision, which leaves the Modelo 232 verdict unknown the way the
        derivation does when it cannot read the statements.
        """
        if self.related_party_records is None:
            return "unbound"
        try:
            return self.related_party_records.revision_marker(tuple(self.operation.supported_filing_years().years))
        except Modelo232RelatedPartyPersistenceError:
            return _RELATED_PARTY_UNREADABLE

    def _ledger_is_unchanged(
        self,
        revision: tuple[str, str] | None,
        sources: _LedgerCataloguesOnDemand | None,
    ) -> bool:
        if revision is not None:
            return self._ledger_revision() == revision
        return self._load_ledger_sources(phase_prefix="recheck_") == (None if sources is None else sources.invoices())

    def _load_custody_count(self) -> NotificationCustodyCount | None:
        """Count documents in local custody, or nothing when no reader is bound.

        Read inside the capture window and rechecked at its close like every
        other source: a document landing mid-capture would otherwise let AEAT
        Sync publish a count that was never true at any single instant.
        """
        if self.notification_custody_reader is None:
            return None
        return self.notification_custody_reader.count()

    def _recount_custody(self, prior: NotificationCustodyCount | None) -> int | None:
        """The custody count a full read would give now, or nothing when no reader is bound."""
        if self.notification_custody_reader is None or prior is None:
            return None
        return self.notification_custody_reader.recount(prior)

    def _load_verification_reports(self) -> VerificationReportCatalogue | None:
        """Read the verification catalogue, or nothing when no host bound one.

        Loaded inside the capture window and re-read at its close like every
        other source, because a report that lands mid-capture would let Home
        offer work against a blocker that no longer exists.
        """
        if self.verification_repository is None:
            return None
        return require_verification_report_coordinates_current(
            self.verification_repository.load(),
            operation=self.operation,
        )

    def _load_ledger_sources(self, *, phase_prefix: str = "") -> InvoiceCatalogue | None:
        """Read the invoice store again at a capture's close, as the value the guard compares.

        Used only when a store states no revision: the invoices are then the
        capture's identity, and an equal catalogue means none was written
        between the two reads. The ledger's rows have no such stand-in, because
        nothing reads them whole; a store that holds them states a revision.
        """
        ports = self.ledger_action_ports
        if ports is None:
            return None
        return _timed(
            f"{phase_prefix}ledger_invoices",
            partial(ports.invoice_repository.load, operation=self.operation),
            count=lambda catalogue: len(catalogue.invoices),
        )

    def _read_ledger(
        self,
        calculation_revisions: Mapping[str, CalculationRevision],
        work_units: WorkUnitCatalogue,
        *,
        sources: InvoiceCatalogue | None,
        ports: LedgerActionPorts,
    ) -> LedgerWorkspaceProjectionV1 | None:
        """Project the Ledger workspace only when its stores were bound."""
        if sources is None:
            return None
        from .ledger.workspace_reader import read_ledger_workspace_projection

        register_reader = self.filed_register_reader
        invoice_reader = self.filed_invoice_reader
        return read_ledger_workspace_projection(
            bucket_id=self.profile_id,
            ports=ports,
            calculation_revisions=calculation_revisions,
            work_units=work_units,
            register_reader=(lambda _revision: None) if register_reader is None else register_reader(work_units),
            invoice_reader=(lambda _revision: None) if invoice_reader is None else invoice_reader(work_units),
            invoices=sources,
            authority=self.operation,
        )

    def _read_ledger_to_fix(
        self,
        sources: _LedgerCataloguesOnDemand | None,
        *,
        ports: LedgerActionPorts,
        sources_revision: tuple[str, str] | None,
        prepare_in_background: bool = False,
    ) -> int | StoredAnswerFigure | None:
        """Count the movements the ledger's readiness check finds something to fix in, or ``None`` when it cannot.

        The kept readiness outcomes answer while every year's is current, with
        no catalogue decoded; otherwise the check runs over the decoded
        catalogues. With ``prepare_in_background`` and a session that keeps a
        background refresh, a stale outcome is not checked here: the refresh is
        asked for and the count is being prepared. A check the pinned authority
        refuses for a year the ledger holds leaves the count unmeasured: Home
        then says so instead of claiming none.
        """
        if sources is None:
            return None
        from .ledger.whole_ledger_readiness import (
            kept_movements_to_fix,
            ledger_movements_to_fix,
            tallied_readiness_periods,
        )

        try:
            kept = kept_movements_to_fix(bucket_id=self.profile_id, ports=ports)
            if kept is not None:
                return kept
            memory = self.capture_memory
            if (
                prepare_in_background
                and memory is not None
                and memory.keeps_stored_answers_refresh()
                and ports.readiness_store is not None
                and tallied_readiness_periods(ports, operation=self.operation) is not None
            ):
                _LOGGER.info("Home's count of movements to fix being prepared: a kept readiness outcome is not current")
                memory.refresh_stored_answers()
                return StoredAnswerFigure.BEING_PREPARED
            return ledger_movements_to_fix(
                bucket_id=self.profile_id,
                ports=ports,
                invoices=sources.invoices(),
                sources_revision=sources_revision,
            )
        except InternalInvariantError:
            raise
        except CadrumoError:
            return None

    def _read_modelo(self, work_units: WorkUnitCatalogue) -> tuple[ModeloWorkspaceProjectionV1, ...] | None:
        """Project every current work unit, or refuse the whole Modelo source.

        A profile holding no work yields an empty tuple, which is a proven
        empty portfolio rather than an unread one.

        A unit the bundled registry cannot inspect refuses the SOURCE, not the
        session: a partial tuple would silently omit a declaration the profile
        holds, and letting the failure escape would take Home, Ledger,
        Declarations and AEAT Sync down with it for one unsupported modelo.
        """
        if self.modelo_projection_reader is None:
            return None
        reader = self.modelo_projection_reader
        try:
            return tuple(reader(unit) for unit in work_units.values())
        except (ValueError, LookupError):
            return None

    def _read_aeat_sync(
        self,
        subject_key: str | None,
        *,
        observed_at: UtcInstant,
        filings: tuple[ModeloRecord, ...],
        custody_count: int | None,
        censo_values: Mapping[str, object],
        census_observation: CensalObservation | None = None,
        census_unreadable: bool = False,
        filed_evidence: CalendarEvidenceProjection | None = None,
    ) -> tuple[AeatSyncWorkspaceProjectionV1 | None, NamespacedId]:
        """Project the pre-pull AEAT Sync workspace against composed contracts.

        A profile carrying no NIF has no subject to scope AEAT evidence to.
        Scoping it to the schema's placeholder would produce a workspace whose
        rows a later real pull would refuse as a mixed subject, so the source
        stays unavailable until the profile declares its identity.

        A malformed local projection is likewise a source refusal.  The
        workspace projector remains the boundary that detects it, while this
        installed-session reader prevents one rejected AEAT Sync projection
        from preventing Home and the other workbench sources from rendering.
        Its projector-specific refusal stays distinct from the missing-reader
        refusal so downstream source, admission, and search semantics retain
        the actual cause.
        """
        if self.operation_contracts is None or subject_key is None:
            return None, _AEAT_SYNC_READER_UNAVAILABLE
        from .aeat_sync.workspace_reader import read_local_aeat_sync_workspace_projection

        try:
            return (
                read_local_aeat_sync_workspace_projection(
                    bucket_id=self.profile_id,
                    subject_key=subject_key,
                    observed_at=observed_at,
                    filings=filings,
                    operation_contracts=self.operation_contracts,
                    custody_count=custody_count,
                    censo_values={key: value for key, value in censo_values.items() if isinstance(value, str)},
                    census_observation=census_observation,
                    census_unreadable=census_unreadable,
                    filed_evidence=filed_evidence,
                    reconciliations=None if self.reconciliation_reader is None else self.reconciliation_reader(),
                ),
                _AEAT_SYNC_READER_UNAVAILABLE,
            )
        except AeatSyncWorkspaceProjectionError as error:
            _LOGGER.warning("AEAT Sync workspace projection refused: %s", error)
            return None, _AEAT_SYNC_SNAPSHOT_PROJECTOR_UNAVAILABLE
        except ValidationError as error:
            # Field locations and error types only: the rejected input values are private.
            _LOGGER.warning(
                "AEAT Sync workspace projection failed validation: %s",
                [(detail["loc"], detail["type"]) for detail in error.errors()],
            )
            return None, _AEAT_SYNC_SNAPSHOT_PROJECTOR_UNAVAILABLE
