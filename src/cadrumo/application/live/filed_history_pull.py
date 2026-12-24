"""Pull and reconcile the discovered filed-history grid through its staged sources."""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncGenerator, Callable, Collection, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Protocol, override

if TYPE_CHECKING:
    from ..auth.certificate_secret_backend import CertificateSecretBackendFactory
    from ..auth.protocols import BrowserSessionFactoryPort
    from .iva_remote_state_ports import IvaRemoteStatePort


from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError

from ...core.async_cleanup import has_async_cleanup_failure
from ...core.bucket_pointer import require_active_bucket_id
from ...core.errors.hierarchy import InternalInvariantError
from ...core.logging import get_logger
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..auth.operator_scope_ports import OperatorScopePorts
from ..storage.sync_runs.records import (
    SyncRunRecordRepositoryProtocol,
)
from ..user_profile.access_errors import ProfileAccessRefusedError
from .errors import raise_if_aeat_session_ended
from .filed_data_capture import capture_filed_data_bulk
from .filed_data_ports import (
    DeferredFiledObservations,
    FiledArtefactSink,
    FiledDataCapturePort,
    FiledDataRegisterPort,
    FiledEffectGuard,
    LocalEffectTracker,
    SignedInRegister,
)
from .filed_history_discovery import (
    FiledHistoryDiscoveryPair,
    FiledHistoryDiscoveryReport,
    FiledHistoryOnboardingRun,
    FiledHistoryPairOutcome,
    discover_filed_history,
    readable_register_modelos,
)
from .filed_history_events import (
    FILED_HISTORY_DISCOVERY_REFUSAL_CODE,
    FILED_HISTORY_IVA_WALLET_REFUSAL_CODE,
    FILED_HISTORY_NOTIFICATIONS_REFUSAL_CODE,
    FILED_HISTORY_PHASE_DISCOVERY,
    FILED_HISTORY_PHASE_IVA_WALLET,
    FILED_HISTORY_PHASE_NOTIFICATIONS,
    FiledHistoryEventSink,
    emit_filed_history_phase,
    emit_filed_history_refusal,
)
from .filed_observation_ports import FiledObservationPersistencePorts, FiledObservationProtocol
from .filed_register_ledger import FiledRegisterLedger, FiledRegisterLedgerPort, stop_requested
from .notification_ports import LiveSignedInBrowser, NotificationDocumentsPull, NotificationsPorts
from .remote_state_models import (
    BulkFiledDataCaptureReport,
    FiledCapturePairOutcome,
    FiledDataCaptureFailureRow,
)
from .remote_state_outcomes import bounded_context_text
from .session import SessionWriteReporter

if TYPE_CHECKING:
    from datetime import date, datetime

    from ...core.period import Period
    from ...domain.calculations.registry.schema import ModeloRevision
    from ...domain.deadlines.models import TaxpayerProfile


type FiledHistoryWalletTarget = Callable[[date], Period | None]
"""Name the Modelo 303 declaration the wallet stage reads on a civil date, or ``None`` when none is served."""

IVA_WALLET_SKIPPED_NO_TARGET = "skipped_no_target"
"""Wallet stage status when the backend serves no target declaration, so AEAT is not asked."""

log = get_logger(__name__)


class FiledHistoryDiscoveryPort(Protocol):
    """The discovery step :func:`pull_filed_history` sequences, as a port.

    Exists so the COMPOSITION can be exercised. :func:`discover_filed_history`
    brings up a verified authenticated session, and it is the composition's first
    stage, so reaching for it directly made the sequencing, the failure
    propagation and the notice plumbing unreachable without a certificate. None of
    those need AEAT — only the discovery step does — and a test whose safety
    depends on the machine having no certificate configured is not a test: on a
    box that HAS one it stops refusing and makes a real authenticated call.

    Narrow on purpose. One boundary, shaped exactly like the function it defaults
    to, rather than a general indirection layer over every stage.
    """

    async def __call__(
        self,
        *,
        filed_data_port: FiledDataCapturePort,
        profile: TaxpayerProfile | None = None,
        today: date | None = None,
        effect_guard: FiledEffectGuard | None = None,
        on_session_write: SessionWriteReporter | None = None,
        operation: PinnedAuthorityOperation,
        year_from: int | None = None,
        year_to: int | None = None,
        register_ledger: FiledRegisterLedgerPort | None = None,
        full: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> FiledHistoryDiscoveryReport: ...


class _UnstoredLedger(FiledRegisterLedgerPort):
    """Hand one stage's register answers to the next within a preview, keeping nothing.

    A preview writes nothing, so what discovery learns is held here in memory
    for the capture of the same operation instead of being asked for twice.
    """

    def __init__(self, stored: FiledRegisterLedgerPort | None) -> None:
        self._stored = stored
        self._held: FiledRegisterLedger | None = None

    @override
    def load(self) -> FiledRegisterLedger:
        if self._held is not None:
            return self._held
        return self._stored.load() if self._stored is not None else FiledRegisterLedger()

    @override
    def store(self, ledger: FiledRegisterLedger) -> None:
        self._held = ledger


class _OneOpenRegister(FiledDataCapturePort):
    """Serve every stage of one pull from the same open register.

    The register is opened, with its one sign-in check and one browser, by the
    first stage that needs it and handed unchanged to the next; a pull that
    finds every answer remembered and nothing new to read opens none.
    """

    def __init__(self, port: FiledDataCapturePort, stack: AsyncExitStack) -> None:
        self._port = port
        self._stack = stack
        self._opened: FiledDataRegisterPort | None = None

    @asynccontextmanager
    @override
    async def open_register(
        self,
        *,
        operation: str,
        authority_operation: PinnedAuthorityOperation,
        effect_guard: FiledEffectGuard | None = None,
        on_session_write: SessionWriteReporter | None = None,
    ) -> AsyncGenerator[FiledDataRegisterPort]:
        if self._opened is None:
            self._opened = await self._stack.enter_async_context(
                self._port.open_register(
                    operation=operation,
                    authority_operation=authority_operation,
                    effect_guard=effect_guard,
                    on_session_write=on_session_write,
                )
            )
        yield self._opened

    @property
    def signed_in(self) -> LiveSignedInBrowser | None:
        """Return the verified session and browser of the open register, when it is open and lends them."""
        opened = self._opened
        return opened.signed_in if isinstance(opened, SignedInRegister) else None

    @override
    async def capture_source_observations(
        self,
        revision: ModeloRevision,
        *,
        filing_year: int,
        period: Period,
        artefact_sink: FiledArtefactSink | None = None,
        operation: str,
        effect_guard: FiledEffectGuard | None = None,
        on_session_write: SessionWriteReporter | None = None,
        authority_operation: PinnedAuthorityOperation,
    ) -> tuple[FiledObservationProtocol, ...]:
        return await self._port.capture_source_observations(
            revision,
            filing_year=filing_year,
            period=period,
            artefact_sink=artefact_sink,
            operation=operation,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
            authority_operation=authority_operation,
        )

    @override
    async def capture_source_observations_deferred(
        self,
        revision: ModeloRevision,
        *,
        filing_year: int,
        period: Period,
        operation: str,
        effect_guard: FiledEffectGuard | None = None,
        on_session_write: SessionWriteReporter | None = None,
        authority_operation: PinnedAuthorityOperation,
    ) -> DeferredFiledObservations:
        return await self._port.capture_source_observations_deferred(
            revision,
            filing_year=filing_year,
            period=period,
            operation=operation,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
            authority_operation=authority_operation,
        )


def filed_history_pair_outcomes(
    discovery: FiledHistoryDiscoveryReport,
    capture: BulkFiledDataCaptureReport,
    *,
    not_planned: Collection[tuple[str, int]] = (),
) -> tuple[FiledHistoryPairOutcome, ...]:
    """Join the bulk capture's failure and observation facts onto every discovered pair.

    ``not_planned`` names the discovered pairs that were deliberately left out of
    the capture. They are reported as never walked; any other pair the capture
    does not account for is a defect.
    """
    capture.require_consistent()
    failures_by_pair: dict[tuple[str, int], FiledDataCaptureFailureRow] = {}
    for failure in capture.failures:
        failures_by_pair.setdefault((failure.modelo, failure.year), failure)
    capture_by_pair = {(pair.modelo, pair.year): pair for pair in capture.pair_outcomes}
    capture_by_pair.update(
        {
            (modelo, year): FiledCapturePairOutcome(
                modelo=modelo,
                year=year,
                walk_attempted=False,
                walk_completed=False,
                row_count=0,
                reached_count=0,
                captured_count=0,
            )
            for modelo, year in not_planned
            if (modelo, year) not in capture_by_pair
        }
    )
    return tuple(_filed_history_pair_outcome(pair, failures_by_pair, capture_by_pair) for pair in discovery.pairs)


def _filed_history_pair_outcome(
    pair: FiledHistoryDiscoveryPair,
    failures_by_pair: Mapping[tuple[str, int], FiledDataCaptureFailureRow],
    capture_by_pair: Mapping[tuple[str, int], FiledCapturePairOutcome],
) -> FiledHistoryPairOutcome:
    """Project one discovery pair without conflating a typed refusal with a zero row count."""
    coordinate = (pair.modelo, pair.ejercicio)
    failure = failures_by_pair.get(coordinate)
    capture = capture_by_pair.get(coordinate)
    if capture is None:
        raise InternalInvariantError("filed-history discovery coordinate has no planned capture accounting")
    outcome = FiledHistoryPairOutcome(
        modelo=pair.modelo,
        ejercicio=pair.ejercicio,
        signals=pair.signals,
        walk_attempted=capture.walk_attempted,
        walk_completed=capture.walk_completed,
        row_count=capture.row_count,
        reached_count=capture.reached_count,
        captured_count=capture.captured_count,
        listing_remembered=capture.listing_remembered,
        held_count=capture.held_count,
        limit_skipped_count=capture.limit_skipped_count,
        refused=failure is not None,
        failure_type=failure.error_type if failure is not None else None,
        failure_message=failure.message if failure is not None else None,
    )
    outcome.require_consistent()
    return outcome


async def _capture_discovered_filed_history(
    walk_pairs: Sequence[tuple[str, int]],
    *,
    filed_data_port: FiledDataCapturePort,
    output_root: Path,
    ports: FiledObservationPersistencePorts,
    limit: int | None,
    dry_run: bool,
    sync_run_repository: SyncRunRecordRepositoryProtocol | None,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    events: FiledHistoryEventSink | None = None,
    read_held: bool = False,
    answered_since: datetime | None = None,
    cancelled: Callable[[], bool] | None = None,
    operation: PinnedAuthorityOperation,
) -> BulkFiledDataCaptureReport:
    """Capture exactly the nominated pairs, in discovery's walk order."""
    return await capture_filed_data_bulk(
        filed_data_port=filed_data_port,
        output_root=output_root,
        ports=ports,
        pairs=walk_pairs,
        limit=limit,
        dry_run=dry_run,
        sync_run_repository=sync_run_repository,
        effect_guard=effect_guard,
        on_session_write=on_session_write,
        events=events,
        read_held=read_held,
        answered_since=answered_since,
        cancelled=cancelled,
        operation=operation,
    )


@dataclass(frozen=True, slots=True)
class _FiledHistoryIvaWalletStage:
    status: str
    divergence: str | None
    blocked: bool
    failure: str | None = None


async def capture_filed_history_iva_wallet(
    *,
    iva_remote_state_port: IvaRemoteStatePort,
    iva_wallet_target: FiledHistoryWalletTarget,
    resolved_today: date,
    output_root: Path,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    events: FiledHistoryEventSink | None = None,
    operation: PinnedAuthorityOperation,
) -> _FiledHistoryIvaWalletStage:
    """Capture the independent IVA wallet stage, retaining its typed partial-failure boundary.

    The wallet is read for the declaration ``iva_wallet_target`` names on
    ``resolved_today``. When it names none, AEAT is not asked and the stage
    reports :data:`IVA_WALLET_SKIPPED_NO_TARGET`. A target that cannot be
    resolved fails this stage alone, like a failed read.
    """
    tracker = LocalEffectTracker(effect_guard) if effect_guard is not None else None
    try:
        from .iva_remote_state import capture_iva_compensation_wallet

        target = iva_wallet_target(resolved_today)
        if target is None:
            return _FiledHistoryIvaWalletStage(status=IVA_WALLET_SKIPPED_NO_TARGET, divergence=None, blocked=False)
        wallet = await capture_iva_compensation_wallet(
            ports=iva_remote_state_port,
            target_year=target.filing_year,
            target_period=target,
            output_root=output_root,
            effect_guard=tracker.enter if tracker is not None else None,
            on_session_write=on_session_write,
            authority_operation=operation,
        )
    except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
        raise
    except Exception as exc:
        if has_async_cleanup_failure(exc) or (tracker is not None and (tracker.started or tracker.failed)):
            raise
        raise_if_aeat_session_ended(exc)
        await emit_filed_history_refusal(events, FILED_HISTORY_IVA_WALLET_REFUSAL_CODE)
        return _FiledHistoryIvaWalletStage(
            status="failed",
            divergence=None,
            blocked=False,
            failure=f"iva_wallet: {bounded_context_text(exc)}",
        )
    return _FiledHistoryIvaWalletStage(
        status="reconciled",
        divergence=wallet.divergence,
        blocked=wallet.blocked,
    )


@dataclass(frozen=True, slots=True)
class _FiledHistoryNotificationsStage:
    status: str
    row_count: int
    failure: str | None = None


async def capture_filed_history_notifications(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    browser_session_factory: BrowserSessionFactoryPort,
    notifications_ports: NotificationsPorts,
    operator_scope_ports: OperatorScopePorts,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    events: FiledHistoryEventSink | None = None,
    operation: PinnedAuthorityOperation,
    signed_in: LiveSignedInBrowser | None = None,
) -> _FiledHistoryNotificationsStage:
    """Capture notifications without allowing an independent failure to erase filed history.

    ``signed_in`` is the pull's verified session with its open browser; with it
    the stage neither proves the session again nor starts a browser.
    """
    tracker = LocalEffectTracker(effect_guard) if effect_guard is not None else None
    try:
        from .notifications import capture_notifications_with_outcome

        outcome = await capture_notifications_with_outcome(
            bucket_id=require_active_bucket_id(),
            ports=notifications_ports,
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            browser_session_factory=browser_session_factory,
            operator_scope_ports=operator_scope_ports,
            effect_guard=tracker.enter if tracker is not None else None,
            on_session_write=on_session_write,
            authority_operation=operation,
            operation="live-filed-read",
            signed_in=signed_in,
        )
    except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
        raise
    except Exception as exc:
        if has_async_cleanup_failure(exc) or (tracker is not None and (tracker.started or tracker.failed)):
            raise
        raise_if_aeat_session_ended(exc)
        await emit_filed_history_refusal(events, FILED_HISTORY_NOTIFICATIONS_REFUSAL_CODE)
        return _FiledHistoryNotificationsStage(
            status="failed",
            row_count=0,
            failure=f"notificaciones: {bounded_context_text(exc)}",
        )
    return _FiledHistoryNotificationsStage(
        status="captured",
        row_count=len(outcome.snapshot.rows),
        failure=_documents_failure(outcome.documents),
    )


def _documents_failure(documents: NotificationDocumentsPull) -> str | None:
    """Name the read messages whose PDF AEAT did not serve this time."""
    if not documents.failed:
        return None
    return f"notificaciones: PDF not downloaded: {', '.join(documents.failed)}"


async def pull_filed_history(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    browser_session_factory: BrowserSessionFactoryPort,
    operator_scope_ports: OperatorScopePorts,
    filed_data_port: FiledDataCapturePort,
    iva_remote_state_port: IvaRemoteStatePort,
    notifications_ports: NotificationsPorts,
    ports: FiledObservationPersistencePorts,
    output_root: Path,
    iva_wallet_target: FiledHistoryWalletTarget,
    profile: TaxpayerProfile | None = None,
    today: date | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    discover: FiledHistoryDiscoveryPort = discover_filed_history,
    sync_run_repository: SyncRunRecordRepositoryProtocol | None = None,
    events: FiledHistoryEventSink | None = None,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    full: bool = False,
    cancelled: Callable[[], bool] | None = None,
    operation: PinnedAuthorityOperation,
) -> FiledHistoryOnboardingRun:
    """Sequence discovery, bulk filed capture, IVA wallet and notificaciones.

    Discovery and the capture read the register through one sweep: discovery
    asks what the ledger says is still to ask, stores the answers, and the
    capture reads those answers and fetches only the declarations not yet held,
    on the same open register, with one sign-in check and one browser.

    Composes existing primitives and adds no capture mechanism of its own. In
    particular it does NOT wrap the register walk in its own error handling: the
    bulk sweep already absorbs any walk failure — including the truncated-page
    refusal — into a typed failure row and continues to the next pair. Wrapping it
    again would duplicate that authority and could swallow the very failure row
    the taxonomy exists to produce.

    Each later stage is guarded separately so a partial run reports which stage
    failed rather than collapsing into one error. That matters because these
    stages are independent: a notificaciones timeout says nothing about whether
    the filed capture succeeded, and losing the capture report to an unrelated
    failure would waste a long authenticated sweep.

    Args:
        certificate_secret_backend_factory: Creates the secure certificate-secret backend.
        browser_session_factory: Creates the authenticated browser session.
        operator_scope_ports: Operator-scope capabilities used by authenticated stages.
        iva_remote_state_port: Composed IVA wallet acquisition and persistence port.
        notifications_ports: Composed notifications query and snapshot persistence bundle.
        output_root: Root the capture writes its encrypted stores under.
        iva_wallet_target: Names the Modelo 303 declaration the wallet stage
            reads on the resolved date; when it names none the stage is
            skipped and reported as :data:`IVA_WALLET_SKIPPED_NO_TARGET`.
        ports: Composed filed-observation persistence and transformation ports.
        profile: The taxpayer's declared :class:`TaxpayerProfile`, supplying the load-bearing
            discovery signal. ``None`` yields a run with no taxpayer-specific
            denominator, reported as such.
        today: Reference date for applicability and the year span.
        year_from: First filing year to pull; the first supported filing year when omitted.
        year_to: Last filing year to pull; the current year when omitted.
        limit: Optional cap on captured declaraciones, forwarded unchanged.
        dry_run: Read the discovered filed-declaration scope without persisting
            observations, evidence, calculation observations, or a sync-run
            provenance record. IVA-wallet and notification captures are omitted
            because they are separate persisted remote-state stages.
        discover: The discovery step to sequence, defaulting to
            :func:`discover_filed_history`. Injected so the composition itself is
            reachable without an authenticated session; production never passes it.
        filed_data_port: Composed filed-data acquisition capability. The same
            bundle is used for discovery, register walks, and source capture.
        sync_run_repository: Completed-run persistence port forwarded to the
            bulk capture after discovery finds a supported pair.
        events: Optional operation event emitter that receives only stable stage
            identifiers, safe unit counters, and stable refusal scopes.
        effect_guard: Optional authorization fence around each local persisted effect.
        on_session_write: Record provider session writes from each authenticated stage.
        full: Ask the register for every pair and read every receipt, whatever is remembered or held.
        cancelled: Whether the caller wants the register sweep to stop between
            two requests; what was read stands and the rest is reported as not asked.
        operation: Generation-pinned authority operation.

    Returns:
        The composed :class:`FiledHistoryOnboardingRun`.
    """
    from ...core.time.clock import now, today_madrid

    resolved_today = today or today_madrid()
    await emit_filed_history_phase(events, FILED_HISTORY_PHASE_DISCOVERY)
    began = now()
    if dry_run:
        ports = replace(ports, register_ledger=_UnstoredLedger(ports.register_ledger))
    async with AsyncExitStack() as register_scope:
        one_register = _OneOpenRegister(filed_data_port, register_scope)
        stage_began = monotonic()
        discovery = await discover(
            filed_data_port=one_register,
            profile=profile,
            today=resolved_today,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
            operation=operation,
            year_from=year_from,
            year_to=year_to,
            register_ledger=ports.register_ledger,
            full=full,
            cancelled=cancelled,
        )
        _log_stage("discovery", stage_began, pairs=len(discovery.walk_pairs))
        # A modelo Cadrumo has no register read for is not a failed read of it: the
        # pair stays in the outcome as never walked.
        readable = readable_register_modelos(operation)
        walk_pairs = tuple(pair for pair in discovery.walk_pairs if pair[0] in readable)
        if not walk_pairs:
            await emit_filed_history_refusal(events, FILED_HISTORY_DISCOVERY_REFUSAL_CODE)
            return FiledHistoryOnboardingRun(
                pairs=(),
                dry_run=dry_run,
                carries_a_taxpayer_specific_denominator=discovery.carries_a_taxpayer_specific_denominator,
                scoping_signal=discovery.scoping_signal,
                stage_failures=("discovery: no modelo/ejercicio pair to walk",),
            )

        stage_began = monotonic()
        capture = await _capture_discovered_filed_history(
            walk_pairs,
            filed_data_port=one_register,
            output_root=output_root,
            ports=ports,
            limit=limit,
            dry_run=dry_run,
            sync_run_repository=sync_run_repository,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
            events=events,
            # Discovery has just asked everything a full sync asks: the capture
            # reads those answers and fetches every receipt again.
            read_held=full,
            answered_since=began,
            cancelled=cancelled,
            operation=operation,
        )
        pairs = filed_history_pair_outcomes(
            discovery, capture, not_planned=frozenset(discovery.walk_pairs) - frozenset(walk_pairs)
        )
        _log_stage("capture", stage_began, pairs=len(walk_pairs))
        if dry_run or stop_requested(cancelled):
            iva_wallet = _FiledHistoryIvaWalletStage(status="not_attempted", divergence=None, blocked=False)
            notifications = _FiledHistoryNotificationsStage(status="not_attempted", row_count=0)
        else:
            if profile is not None:
                await emit_filed_history_phase(events, FILED_HISTORY_PHASE_IVA_WALLET)
                stage_began = monotonic()
                iva_wallet = await capture_filed_history_iva_wallet(
                    iva_remote_state_port=iva_remote_state_port,
                    iva_wallet_target=iva_wallet_target,
                    resolved_today=resolved_today,
                    output_root=output_root,
                    effect_guard=effect_guard,
                    on_session_write=on_session_write,
                    events=events,
                    operation=operation,
                )
                _log_stage("iva_wallet", stage_began)
            else:
                iva_wallet = _FiledHistoryIvaWalletStage(status="not_attempted", divergence=None, blocked=False)
            await emit_filed_history_phase(events, FILED_HISTORY_PHASE_NOTIFICATIONS)
            stage_began = monotonic()
            shared = one_register.signed_in
            notifications = await capture_filed_history_notifications(
                certificate_secret_backend_factory=certificate_secret_backend_factory,
                browser_session_factory=browser_session_factory,
                notifications_ports=notifications_ports,
                operator_scope_ports=operator_scope_ports,
                effect_guard=effect_guard,
                on_session_write=on_session_write,
                events=events,
                operation=operation,
                signed_in=shared,
            )
            _log_stage("notifications", stage_began, shared_session=int(shared is not None))
    stage_failures = _onboarding_stage_failures(discovery, capture, iva_wallet, notifications)

    return FiledHistoryOnboardingRun(
        pairs=pairs,
        dry_run=dry_run,
        captured_count=capture.captured_count,
        reached_count=capture.reached_count,
        scoping_signal=discovery.scoping_signal,
        carries_a_taxpayer_specific_denominator=discovery.carries_a_taxpayer_specific_denominator,
        iva_wallet_status=iva_wallet.status,
        iva_wallet_divergence=iva_wallet.divergence,
        iva_wallet_blocked=iva_wallet.blocked,
        notificaciones_status=notifications.status,
        notificaciones_row_count=notifications.row_count,
        stage_failures=stage_failures,
        sync_run_ref=capture.sync_run_ref,
        evidence_notices=capture.evidence_notices,
        recapture_notices=capture.recapture_notices,
    )


def _log_stage(stage: str, began: float, **counts: int) -> None:
    """Log how long one stage of the pull took, with counts only."""
    detail = "".join(f" {name}={count}" for name, count in counts.items())
    log.info("filed history stage=%s seconds=%.2f%s", stage, monotonic() - began, detail)


def _onboarding_stage_failures(
    discovery: FiledHistoryDiscoveryReport,
    capture: BulkFiledDataCaptureReport,
    iva_wallet: _FiledHistoryIvaWalletStage,
    notifications: _FiledHistoryNotificationsStage,
) -> tuple[str, ...]:
    nominated_coordinates = set(discovery.walk_pairs)
    # Capture is exact, so every failure should map to a nominated pair that
    # carries it; surface any that does not instead of dropping it.
    capture_stage_failures = tuple(
        f"filed_capture: modelo {failure.modelo} ejercicio {failure.year}: {failure.error_type}"
        for failure in capture.failures
        if (failure.modelo, failure.year) not in nominated_coordinates
    )
    stage_failures = (
        capture_stage_failures
        + _unread_declaration_failures(capture)
        + tuple(failure for failure in (iva_wallet.failure, notifications.failure) if failure is not None)
    )

    return stage_failures


def _unread_declaration_failures(capture: BulkFiledDataCaptureReport) -> tuple[str, ...]:
    """Name, by pair and error type, the declarations the register listed and the capture did not keep.

    A pair's own outcome carries only its first failure, so a run that stored
    part of what a pair lists would otherwise read as that pair answered.
    """
    listed = {(pair.modelo, pair.year): pair.row_count for pair in capture.pair_outcomes}
    unread = Counter(
        (failure.modelo, failure.year, failure.error_type)
        for failure in capture.failures
        if failure.expediente_id is not None
    )
    return tuple(
        f"filed_capture: modelo {modelo} ejercicio {year}: {count} of {listed.get((modelo, year), count)} "
        f"listed declarations not read: {error_type}"
        for (modelo, year, error_type), count in unread.items()
    )


__all__ = ["IVA_WALLET_SKIPPED_NO_TARGET", "FiledHistoryWalletTarget", "pull_filed_history"]
