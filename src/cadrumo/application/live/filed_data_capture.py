"""Filed-declaration capture services for live AEAT workflows.

The listing helpers read AEAT declaration-register rows without downloading
artefacts. The capture helpers download the selected filed-declaration artefacts
through the authenticated Sede adapter, persist encrypted
:class:`~cadrumo.application.live.filed_observation_ports.FiledObservationProtocol`
payloads and artefacts, promote extracted casillas into registry-grounded
calculation observations, and attempt to stamp matching current
:class:`~ModeloRecord` filings with live
:class:`~ExternalEvidence`.

Source capture resolves a law-determined
:class:`~cadrumo.domain.calculations.registry.schema.ModeloRevision` through a
generation-pinned registry operation before
asking the Sede adapter which prior declarations a target filing needs, so
cross-period inputs remain registry-authored rather than adapter-inferred. The
module never creates a remote submission or mutates AEAT state; filing-record
stamping is local evidence enrollment against an existing current record.

See Also:
    :class:`~cadrumo.application.live.filed_data_ports.FiledDataCapturePort`
        Supplies the authenticated register and source-capture capabilities.
    :func:`cadrumo.application.live.filed_capture_finalizer.finalize_filed_capture`
        Persists the latest captured filed observations as calculation-history
        evidence, and is the function this module actually calls. Each
        registry-enrollment refusal becomes a typed
        :class:`~application.live.remote_state_models.FiledDataCaptureFailureRow`, raised under
        ``FAIL_FAST`` and reported under ``BEST_EFFORT``.
    :func:`cadrumo.application.live.filed_observation_persistence.enroll_filed_justificante_evidence`
        Persists matching justificante metadata and stamps current filing
        records when the receipt matches.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError

from ...core.async_cleanup import has_async_cleanup_failure
from ...core.bucket_pointer import require_active_bucket_id
from ...core.errors.hierarchy import InternalInvariantError
from ...core.json_contract import Notice
from ...core.logging import get_logger
from ...core.period import Period
from ...core.sync_surface import SyncSurface
from ...core.time.clock import now, today_madrid
from ..storage.sync_runs.persist import record_sync_run
from ..storage.sync_runs.records import (
    SyncRunRecordRepositoryProtocol,
    bounded_scope_description,
    coverage_of,
    sync_run_record_key,
)
from ..user_profile.access_errors import ProfileAccessRefusedError
from .errors import (
    LiveAeatSessionEndedError,
    LiveApplicationError,
    LiveApplicationInputError,
    raise_if_aeat_session_ended,
)
from .filed_capture_accumulator import (
    FiledCaptureAccumulator,
    filed_document_not_held_failure,
    filed_figures_unread_failure,
    submitted_file_extraction_notices,
)
from .filed_capture_finalizer import FiledCaptureFailurePolicy, finalize_filed_capture
from .filed_capture_queries import (
    await_filed_register_walk,
    filed_data_capture_failure_row,
    plan_filed_capture_pair_queries,
    plan_filed_capture_queries,
    register_failure_row,
)
from .filed_data import (
    select_declarations_for_capture,
)
from .filed_data_ports import (
    DeferredFiledObservation,
    DownloadsApartFromTheForm,
    FiledDataCapturePort,
    FiledDataRegisterPort,
    FiledEffectGuard,
    FiledRegisterDeclarationProtocol,
    FiledReturnDownloads,
)
from .filed_held_state import (
    FiledHeldState,
    filed_document_not_held_reason,
    filed_document_read_with_its_design,
    filed_figures_unread_reason,
    filed_held_states,
)
from .filed_history_events import (
    FILED_HISTORY_DECLARATION_PROGRESS_UNIT,
    FILED_HISTORY_DECLARATION_REFUSAL_CODE,
    FILED_HISTORY_PAIR_PROGRESS_UNIT,
    FILED_HISTORY_PAIR_REFUSAL_CODE,
    FILED_HISTORY_PHASE_DECLARATION_CAPTURE,
    FILED_HISTORY_PHASE_FINALIZATION,
    FILED_HISTORY_PHASE_PAIR_WALK,
    FILED_HISTORY_PHASE_PERSISTENCE,
    FILED_HISTORY_PHASE_PROVENANCE,
    FILED_HISTORY_PHASE_REGISTER_ACCESS,
    FiledHistoryEventSink,
    emit_filed_history_phase,
    emit_filed_history_progress,
    emit_filed_history_refusal,
)
from .filed_observation_ports import FiledObservationPersistencePorts, FiledObservationProtocol
from .filed_receipt_read_ahead import FiledReceiptsReadAhead
from .filed_register_ledger import (
    FiledRegisterLedger,
    FiledRegisterLedgerPort,
    FiledRegisterReading,
    filed_register_sweep_needed,
    read_filed_register,
    stop_requested,
    store_filed_register_ledger,
)
from .filed_register_sweep import FiledRegisterAnswerKind, FiledRegisterPairAnswer
from .filed_return_downloads import FiledReturnDownloadPool
from .remote_state_models import (
    BulkFiledDataCaptureReport,
    FiledCapturePairOutcome,
    FiledDataCaptureFailureRow,
    FiledDataCaptureReport,
    SourceFiledDataCaptureReport,
)
from .session import SessionWriteReporter

if TYPE_CHECKING:
    from datetime import datetime

    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


async def capture_filed_data(
    *,
    filed_data_port: FiledDataCapturePort,
    modelo: str,
    year: int,
    output_root: Path,
    ports: FiledObservationPersistencePorts,
    period: Period | None = None,
    expediente_id: str | None = None,
    limit: int | None = None,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    operation: PinnedAuthorityOperation,
) -> FiledDataCaptureReport:
    """Capture filed-declaration artefacts and return a :class:`FiledDataCaptureReport`.

    The report accounts for persisted observation manifests, encrypted artefact
    references, saved justificante CSVs, stamped
    :class:`~ModeloRecord` ids, conflicts, and calculation
    observation keys produced from the captured AEAT rows.
    """
    accumulator = FiledCaptureAccumulator(operation=operation)
    bucket_id = require_active_bucket_id()

    async with filed_data_port.open_register(
        operation="live-filed-read",
        authority_operation=operation,
        effect_guard=effect_guard,
        on_session_write=on_session_write,
    ) as register:
        declarations = await await_filed_register_walk(
            register.walk(modelo=modelo, ejercicio=year),
            modelo=modelo,
            year=year,
            timeout_ms=register.walk_timeout_ms,
        )
        selected = select_declarations_for_capture(
            declarations,
            period=period,
            expediente_id=expediente_id,
            limit=limit,
        )
        for declaration in selected:
            if effect_guard is None:
                observation = await register.capture_observation(
                    declaration,
                    artefact_sink=ports.observation_persistence.persist_artefact,
                )
                accumulator.absorb(observation, ports=ports, bucket_id=bucket_id, output_root=output_root)
            else:
                # Download remote bytes without holding a commit fence. Persist
                # the artefacts and their local evidence under one fresh fence.
                deferred = await register.capture_observation_deferred(declaration)
                async with effect_guard():
                    observation = deferred.persist_artefacts(ports.observation_persistence.persist_artefact)
                    accumulator.absorb(observation, ports=ports, bucket_id=bucket_id, output_root=output_root)

    if effect_guard is None:
        finalization = finalize_filed_capture(
            tuple(accumulator.observations_for_calculation),
            justificante_csvs_by_observation=accumulator.justificante_csvs_by_observation,
            policy=FiledCaptureFailurePolicy.FAIL_FAST,
            ports=ports,
            operation=operation,
        )
    else:
        async with effect_guard():
            finalization = finalize_filed_capture(
                tuple(accumulator.observations_for_calculation),
                justificante_csvs_by_observation=accumulator.justificante_csvs_by_observation,
                policy=FiledCaptureFailurePolicy.FAIL_FAST,
                ports=ports,
                operation=operation,
            )
    calculation_observation_keys = finalization.calculation_observation_keys

    return FiledDataCaptureReport(
        output_root=str(output_root),
        modelo=modelo,
        year=year,
        **accumulator.capture_report_fields(),
        calculation_observation_count=len(calculation_observation_keys),
        calculation_observation_keys=tuple(calculation_observation_keys),
    )


log = get_logger(__name__)


def _declarations_within_limit(
    declarations: tuple[FiledRegisterDeclarationProtocol, ...],
    *,
    limit: int | None,
    reached_count: int,
) -> tuple[FiledRegisterDeclarationProtocol, ...] | None:
    """Narrow one batch to what remains under the cap, or ``None`` once it is met.

    ``None`` means the sweep is finished rather than that this batch is empty:
    an already-met cap stops the walk, so the caller breaks rather than skipping
    to the next modelo/year pair.
    """
    if limit is None:
        return declarations
    remaining = limit - reached_count
    if remaining <= 0:
        return None
    return declarations[:remaining]


@dataclass(frozen=True, slots=True)
class _DeferredFiledDeclarationCapture:
    deferred: DeferredFiledObservation


@dataclass(frozen=True, slots=True)
class _ImmediateFiledDeclarationCapture:
    observation: FiledObservationProtocol


def _require_deferred_filed_capture(
    deferred: DeferredFiledObservation | None,
) -> _DeferredFiledDeclarationCapture:
    if deferred is None:
        raise InternalInvariantError("deferred filed capture was not returned")
    return _DeferredFiledDeclarationCapture(deferred)


def _require_immediate_filed_capture(
    observation: FiledObservationProtocol | None,
) -> _ImmediateFiledDeclarationCapture:
    if observation is None:
        raise InternalInvariantError("filed capture observation was not returned")
    return _ImmediateFiledDeclarationCapture(observation)


async def _record_filed_declaration_capture_failure(
    exc: Exception,
    declaration: FiledRegisterDeclarationProtocol,
    *,
    modelo: str,
    year: int,
    failures: list[FiledDataCaptureFailureRow],
    events: FiledHistoryEventSink | None,
) -> None:
    """Keep cleanup failures fatal; record ordinary declaration failures and their safe scope."""
    if has_async_cleanup_failure(exc):
        raise exc
    # Types only: the message of either may hold what the AEAT answered.
    log.info(
        "filed declaration read gave up modelo=%s ejercicio=%d error=%s cause=%s",
        modelo,
        year,
        type(exc).__name__,
        "none" if exc.__cause__ is None else type(exc.__cause__).__name__,
    )
    failures.append(
        filed_data_capture_failure_row(
            modelo=modelo,
            year=year,
            declaration=declaration,
            error=exc,
        ),
    )
    await emit_filed_history_refusal(events, FILED_HISTORY_DECLARATION_REFUSAL_CODE)


async def _capture_filed_declaration(
    declaration: FiledRegisterDeclarationProtocol,
    *,
    opened_register: FiledDataRegisterPort,
    ports: FiledObservationPersistencePorts,
    dry_run: bool,
    modelo: str,
    year: int,
    failures: list[FiledDataCaptureFailureRow],
    effect_guard: FiledEffectGuard | None,
    events: FiledHistoryEventSink | None,
) -> _DeferredFiledDeclarationCapture | _ImmediateFiledDeclarationCapture | None:
    """Read one declaration, converting ordinary capture errors into failure rows."""
    deferred: DeferredFiledObservation | None = None
    observation: FiledObservationProtocol | None = None
    try:
        if effect_guard is not None and not dry_run:
            deferred = await opened_register.capture_observation_deferred(declaration)
        else:
            observation = await opened_register.capture_observation(
                declaration,
                artefact_sink=None if dry_run else ports.observation_persistence.persist_artefact,
            )
    except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
        raise
    except Exception as exc:
        raise_if_aeat_session_ended(exc)
        await _record_filed_declaration_capture_failure(
            exc,
            declaration,
            modelo=modelo,
            year=year,
            failures=failures,
            events=events,
        )
        return None
    else:
        if effect_guard is not None and not dry_run:
            return _require_deferred_filed_capture(deferred)
        return _require_immediate_filed_capture(observation)


@dataclass(frozen=True, slots=True)
class _HandedReturn:
    """One return whose addresses the form gave and whose downloads were handed to the pool."""

    pair: _FetchedPair
    declaration: FiledRegisterDeclarationProtocol
    download: asyncio.Task[DeferredFiledObservation]


def _register_downloading_apart(
    opened_register: FiledDataRegisterPort | None,
    *,
    limit: int | None,
    dry_run: bool,
    effect_guard: FiledEffectGuard | None,
) -> DownloadsApartFromTheForm | None:
    """Return the register when its downloads are to run while its form goes on, else ``None``.

    Only a capture that holds its bytes for the guarded store pass downloads
    apart. One capped by ``limit`` downloads in place: the cap counts returns
    read, which is not known while a download is still running.
    """
    if effect_guard is None or dry_run or limit is not None:
        return None
    if not isinstance(opened_register, DownloadsApartFromTheForm) or opened_register.concurrent_downloads <= 1:
        return None
    return opened_register


async def _take_filed_declaration(
    declaration: FiledRegisterDeclarationProtocol,
    *,
    register: DownloadsApartFromTheForm,
    pair: _FetchedPair,
    failures: list[FiledDataCaptureFailureRow],
    events: FiledHistoryEventSink | None,
) -> FiledReturnDownloads | None:
    """Take one declaration's addresses on the form, converting ordinary errors into failure rows."""
    try:
        return await register.take_observation_deferred(declaration)
    except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
        raise
    except Exception as exc:
        raise_if_aeat_session_ended(exc)
        await _record_filed_declaration_capture_failure(
            exc, declaration, modelo=pair.code, year=pair.year, failures=failures, events=events
        )
        return None


async def _collect_handed_returns(
    handed: Sequence[_HandedReturn],
    *,
    pool: FiledReturnDownloadPool,
    opened_register: FiledDataRegisterPort,
    ports: FiledObservationPersistencePorts,
    failures: list[FiledDataCaptureFailureRow],
    effect_guard: FiledEffectGuard | None,
    events: FiledHistoryEventSink | None,
    cancelled: Callable[[], bool] | None,
    receipts: FiledReceiptsReadAhead,
) -> int:
    """Wait for the handed downloads and give each pair its returns in the order the form took them.

    A return whose download failed is read again on the form, one at a time
    and in place, now that no other download is running; only a return that
    fails there too is reported. Returns how many returns were read.
    """
    waited = monotonic()
    if not await pool.settle():
        return 0
    read = retried = failed = 0
    for one in handed:
        error = one.download.exception()
        if error is None:
            one.pair.captures.append(_DeferredFiledDeclarationCapture(one.download.result()))
            read += 1
            continue
        if not isinstance(error, Exception) or isinstance(
            error, (ProfileAccessRefusedError, AutomationCustodyError, RefusalError)
        ):
            raise error
        raise_if_aeat_session_ended(error)
        if stop_requested(cancelled):
            break
        # Types only: the message of either may hold what the AEAT answered.
        log.info(
            "filed declaration download gave up modelo=%s ejercicio=%d error=%s cause=%s",
            one.pair.code,
            one.pair.year,
            type(error).__name__,
            "none" if error.__cause__ is None else type(error.__cause__).__name__,
        )
        retried += 1
        captured = await _capture_filed_declaration(
            one.declaration,
            opened_register=opened_register,
            ports=ports,
            dry_run=False,
            modelo=one.pair.code,
            year=one.pair.year,
            failures=failures,
            effect_guard=effect_guard,
            events=events,
        )
        if captured is None:
            failed += 1
            continue
        one.pair.captures.append(captured)
        read += 1
        if isinstance(captured, _DeferredFiledDeclarationCapture):
            receipts.begin(captured.deferred)
    # Whether an address outlives the form's next question shows in how many downloads had to be retried.
    log.info(
        "filed declaration downloads deferred=%d retried=%d failed=%d download_seconds=%.2f waited_seconds=%.2f",
        len(handed),
        retried,
        failed,
        pool.download_seconds,
        monotonic() - waited,
    )
    return read


async def _absorb_filed_declaration_capture(
    captured: _DeferredFiledDeclarationCapture | _ImmediateFiledDeclarationCapture,
    *,
    accumulator: FiledCaptureAccumulator,
    ports: FiledObservationPersistencePorts,
    bucket_id: str,
    output_root: Path,
    dry_run: bool,
    effect_guard: FiledEffectGuard | None,
    reports_unread: bool = False,
) -> None:
    """Persist artefacts under the guard, or absorb the already-read preview."""
    if isinstance(captured, _DeferredFiledDeclarationCapture):
        if effect_guard is None:
            raise InternalInvariantError("deferred filed capture has no effect guard")
        async with effect_guard():
            observation = captured.deferred.persist_artefacts(ports.observation_persistence.persist_artefact)
            accumulator.absorb(
                observation,
                ports=ports,
                bucket_id=bucket_id,
                output_root=output_root,
                reports_unread=reports_unread,
            )
        return
    if effect_guard is not None and not dry_run:
        # Figures read again from held bytes are a local write like any other.
        async with effect_guard():
            accumulator.absorb(
                captured.observation,
                ports=ports,
                bucket_id=bucket_id,
                output_root=output_root,
                reports_unread=reports_unread,
            )
        return
    accumulator.absorb(
        captured.observation,
        ports=ports,
        bucket_id=bucket_id,
        output_root=output_root,
        dry_run=dry_run,
        reports_unread=reports_unread,
    )


def _empty_bulk_filed_capture_report(
    *,
    output_root: Path,
    modelos: Sequence[str],
    year_from: int,
    year_to: int,
    failures: Sequence[FiledDataCaptureFailureRow],
    pair_outcomes: Sequence[FiledCapturePairOutcome],
    dry_run: bool = False,
) -> BulkFiledDataCaptureReport:
    """Build the local-boundary result when no pair can reach the register."""
    report = BulkFiledDataCaptureReport(
        output_root=str(output_root),
        modelos=tuple(modelos),
        year_from=year_from,
        year_to=year_to,
        captured_count=0,
        reached_count=0,
        failed_count=len(failures),
        pair_outcomes=tuple(pair_outcomes),
        observation_paths=(),
        artefact_refs=(),
        justificante_metadata_count=0,
        justificante_csvs=(),
        filing_evidence_stamped_count=0,
        filing_record_ids=(),
        filing_evidence_conflict_count=0,
        filing_evidence_conflict_record_ids=(),
        casilla_count=0,
        calculation_observation_count=0,
        calculation_observation_keys=(),
        failures=tuple(failures),
        dry_run=dry_run,
    )
    report.require_consistent()
    return report


@dataclass(slots=True)
class _FetchedPair:
    """One pair's register rows and what was read of them, held in memory until the single store."""

    code: str
    year: int
    row_count: int
    captures: list[_DeferredFiledDeclarationCapture | _ImmediateFiledDeclarationCapture]


def _pair_outcome(
    code: str,
    year: int,
    *,
    attempted: bool,
    completed: bool,
    row_count: int = 0,
    held_count: int = 0,
    limit_skipped_count: int = 0,
) -> FiledCapturePairOutcome:
    return FiledCapturePairOutcome(
        modelo=code,
        year=year,
        walk_attempted=attempted,
        walk_completed=completed,
        row_count=row_count,
        reached_count=0,
        captured_count=0,
        listing_remembered=completed and not attempted,
        held_count=held_count,
        limit_skipped_count=limit_skipped_count,
    )


def _declaration_key(declaration: FiledRegisterDeclarationProtocol) -> tuple[str, int, Period, str]:
    return declaration.modelo, declaration.ejercicio, declaration.period, declaration.expediente_id


@dataclass(slots=True)
class _HeldReturns:
    """What the profile holds of the returns one capture lists, each read from custody once."""

    ports: FiledObservationPersistencePorts
    operation: PinnedAuthorityOperation
    _read: dict[tuple[str, int, Period, str], FiledObservationProtocol | None] = field(default_factory=dict)

    def observation(self, row: FiledRegisterDeclarationProtocol) -> FiledObservationProtocol | None:
        """Return the stored observation of a listed return, or ``None``."""
        return self._observation(_declaration_key(row))

    def _observation(self, key: tuple[str, int, Period, str]) -> FiledObservationProtocol | None:
        if key not in self._read:
            self._read[key] = self.ports.observation_persistence.held_observation(key)
        return self._read[key]

    def states(self, rows: Sequence[FiledRegisterDeclarationProtocol]) -> dict[str, tuple[FiledHeldState, str | None]]:
        """Return, by expediente, what is held of the returns of one listing, with the reason for what is missing."""
        return filed_held_states(
            rows,
            held_observation=self._observation,
            stored_figures=self.ports.calculation_repository.load_observation,
            operation=self.operation,
        )

    def to_fetch(self, row: FiledRegisterDeclarationProtocol) -> bool:
        """Return whether a listed return's documents are still to be brought from the AEAT."""
        observation = self.observation(row)
        return observation is None or filed_document_not_held_reason(observation) is not None

    def to_store_again(self, observation: FiledObservationProtocol) -> bool:
        """Return whether held figures were read from their document as it is read now, so only storing them is left."""
        return filed_figures_unread_reason(observation) is None and filed_document_read_with_its_design(
            observation, operation=self.operation
        )


def _held_unread_observations(
    rows: Sequence[FiledRegisterDeclarationProtocol],
    *,
    held: _HeldReturns,
) -> tuple[tuple[FiledObservationProtocol, str], ...]:
    """Return, with its reason, each listed return whose document is held and whose figures are not in use yet."""
    unread: list[tuple[FiledObservationProtocol, str]] = []
    states = held.states(rows)
    for row in rows:
        observation = held.observation(row)
        state, reason = states[row.expediente_id]
        if observation is not None and reason is not None and state is FiledHeldState.HELD_FIGURES_UNREAD:
            unread.append((observation, reason))
    return tuple(unread)


def _report_files_not_brought(
    wanted: Sequence[FiledRegisterDeclarationProtocol],
    *,
    asked_now: Sequence[FiledRegisterDeclarationProtocol],
    held: _HeldReturns,
    failures: list[FiledDataCaptureFailureRow],
) -> None:
    """Report each return stored without its submitted file that this run does not ask the AEAT for again.

    One asked for again reports itself: by the failure of its request, or by
    what is stored of it afterwards.
    """
    asked = {_declaration_key(row) for row in asked_now}
    for row in wanted:
        observation = held.observation(row)
        reason = None if observation is None else filed_document_not_held_reason(observation)
        if observation is not None and reason is not None and _declaration_key(row) not in asked:
            failures.append(filed_document_not_held_failure(observation, reason=reason))


def _reread_held_unread(
    unread: Sequence[tuple[FiledObservationProtocol, str]],
    *,
    held: _HeldReturns,
    ports: FiledObservationPersistencePorts,
    failures: list[FiledDataCaptureFailureRow],
    evidence_notices: list[Notice],
) -> tuple[_ImmediateFiledDeclarationCapture, ...]:
    """Take held returns' figures from the bytes in custody again, with no request to the AEAT.

    A return read now is stored like one just fetched; one that still cannot
    be read stays reported, with the reason it was kept with. One already read
    whose figures calculation history did not take is stored again as it is,
    so it is tried on every sync and reported by each one that fails.
    """
    read: list[_ImmediateFiledDeclarationCapture] = []
    for observation, reason in unread:
        if held.to_store_again(observation):
            log.info("filed declaration stored again for calculation history modelo=%s", observation.modelo)
            read.append(_ImmediateFiledDeclarationCapture(observation))
            continue
        try:
            again = ports.transformation.reread_held(
                observation, load_artefact=ports.observation_persistence.load_artefact
            )
        except LiveApplicationError as exc:
            # Types only: the message of either may quote the document.
            log.info(
                "filed declaration held unread modelo=%s ejercicio=%d error=%s cause=%s",
                observation.modelo,
                observation.ejercicio,
                type(exc).__name__,
                "none" if exc.__cause__ is None else type(exc.__cause__).__name__,
            )
            failures.append(filed_figures_unread_failure(observation, reason=reason))
            evidence_notices.extend(submitted_file_extraction_notices(observation))
            continue
        log.info("filed declaration read from held documents modelo=%s ejercicio=%d", again.modelo, again.ejercicio)
        read.append(_ImmediateFiledDeclarationCapture(again))
    return tuple(read)


async def _fetch_pair_declarations(
    query_pairs: Sequence[tuple[str, int]],
    reading: FiledRegisterReading,
    *,
    opened_register: FiledDataRegisterPort | None,
    session_ended: bool = False,
    held: _HeldReturns | None,
    ports: FiledObservationPersistencePorts,
    evidence_notices: list[Notice],
    limit: int | None,
    dry_run: bool,
    failures: list[FiledDataCaptureFailureRow],
    effect_guard: FiledEffectGuard | None,
    events: FiledHistoryEventSink | None,
    pair_outcomes: dict[tuple[str, int], FiledCapturePairOutcome],
    cancelled: Callable[[], bool] | None,
    asked: Callable[[str, int], bool],
    receipts: FiledReceiptsReadAhead,
) -> list[_FetchedPair]:
    """Read from the AEAT every declaration the register listed and Cadrumo does not hold yet.

    Nothing is stored here. ``held`` names the declarations already in custody,
    which are not fetched again; one stored without the submitted file the AEAT
    did not give is not in custody and is fetched again. With no open register only the pair accounting
    is made, which is all there is to do when nothing new was listed. ``asked``
    says whether the register was asked for a pair in this operation: a listing
    it was not asked for is reported as remembered, never as walked.

    ``limit`` caps the declarations read, not the pairs asked: each pair says
    how many of its listed declarations were left unread as held and how many
    because the limit was met.
    """
    fetched: list[_FetchedPair] = []
    reached = 0
    capture_announced = False
    listed: list[tuple[str, int, FiledRegisterPairAnswer]] = []
    apart = _register_downloading_apart(opened_register, limit=limit, dry_run=dry_run, effect_guard=effect_guard)
    pool = (
        None
        if apart is None
        else FiledReturnDownloadPool(
            concurrent=apart.concurrent_downloads, cancelled=cancelled, downloaded=receipts.begin
        )
    )
    handed: list[_HandedReturn] = []
    # Every pair is accounted for by what the register said before any declaration is read.
    for code, year in query_pairs:
        answer = reading.answer(code, year)
        if answer.kind in {FiledRegisterAnswerKind.ROWS, FiledRegisterAnswerKind.NOT_OFFERED}:
            listed.append((code, year, answer))
            continue
        pair_outcomes[code, year] = _pair_outcome(
            code,
            year,
            attempted=answer.kind is not FiledRegisterAnswerKind.NOT_ASKED and asked(code, year),
            completed=False,
        )
        failures.append(register_failure_row(answer))
        await emit_filed_history_refusal(events, FILED_HISTORY_PAIR_REFUSAL_CODE)
    try:
        for code, year, answer in listed:
            wanted = tuple(row for row in answer.rows if held is None or held.to_fetch(row))
            within_limit = _declarations_within_limit(wanted, limit=limit, reached_count=reached) or ()
            # A return held whose figures are not in use yet is neither fetched again nor forgotten.
            unread = () if held is None else _held_unread_observations(answer.rows, held=held)
            pair_outcomes[code, year] = _pair_outcome(
                code,
                year,
                attempted=asked(code, year),
                completed=True,
                row_count=len(answer.rows),
                held_count=len(answer.rows) - len(wanted) - len(unread),
                limit_skipped_count=len(wanted) - len(within_limit),
            )
            reread = (
                ()
                if held is None
                else _reread_held_unread(
                    unread, held=held, ports=ports, failures=failures, evidence_notices=evidence_notices
                )
            )
            reads_nothing = not within_limit or session_ended or (cancelled is not None and cancelled())
            if held is not None:
                _report_files_not_brought(
                    wanted, asked_now=() if reads_nothing else within_limit, held=held, failures=failures
                )
            if reads_nothing:
                if reread:
                    fetched.append(_FetchedPair(code=code, year=year, row_count=len(answer.rows), captures=[*reread]))
                continue
            if opened_register is None:
                raise InternalInvariantError("filed declarations to read but no open register")
            if not capture_announced:
                await emit_filed_history_phase(events, FILED_HISTORY_PHASE_DECLARATION_CAPTURE)
                capture_announced = True
            pair = _FetchedPair(code=code, year=year, row_count=len(answer.rows), captures=[*reread])
            await emit_filed_history_progress(
                events, completed=0, total=len(within_limit), unit_code=FILED_HISTORY_DECLARATION_PROGRESS_UNIT
            )
            for completed, declaration in enumerate(within_limit, start=1):
                began = monotonic()
                if apart is not None and pool is not None:
                    taken = await _take_filed_declaration(
                        declaration, register=apart, pair=pair, failures=failures, events=events
                    )
                    if taken is not None:
                        handed.append(_HandedReturn(pair=pair, declaration=declaration, download=pool.hand(taken)))
                    log.info(
                        "filed declaration addresses taken modelo=%s ejercicio=%d taken=%s seconds=%.2f",
                        code,
                        year,
                        taken is not None,
                        monotonic() - began,
                    )
                else:
                    captured = await _capture_filed_declaration(
                        declaration,
                        opened_register=opened_register,
                        ports=ports,
                        dry_run=dry_run,
                        modelo=code,
                        year=year,
                        failures=failures,
                        effect_guard=effect_guard,
                        events=events,
                    )
                    log.info(
                        "filed declaration read modelo=%s ejercicio=%d read=%s seconds=%.2f",
                        code,
                        year,
                        captured is not None,
                        monotonic() - began,
                    )
                    if captured is not None:
                        pair.captures.append(captured)
                        reached += 1
                        if isinstance(captured, _DeferredFiledDeclarationCapture):
                            receipts.begin(captured.deferred)
                await emit_filed_history_progress(
                    events,
                    completed=completed,
                    total=len(within_limit),
                    unit_code=FILED_HISTORY_DECLARATION_PROGRESS_UNIT,
                )
            fetched.append(pair)
        if pool is not None and opened_register is not None:
            # The form has taken its last address: nothing is read on it again until every download has ended.
            reached += await _collect_handed_returns(
                handed,
                pool=pool,
                opened_register=opened_register,
                ports=ports,
                failures=failures,
                effect_guard=effect_guard,
                events=events,
                cancelled=cancelled,
                receipts=receipts,
            )
    finally:
        if pool is not None:
            await pool.abandon()
    log.info(
        "filed declarations read pairs=%d listed=%d read=%d held=%d over_limit=%d",
        len(query_pairs),
        sum(len(answer.rows) for _code, _year, answer in listed),
        reached,
        sum(pair_outcomes[code, year].held_count for code, year, _answer in listed),
        sum(pair_outcomes[code, year].limit_skipped_count for code, year, _answer in listed),
    )
    return fetched


async def _store_fetched_pairs(
    fetched: Sequence[_FetchedPair],
    *,
    accumulator: FiledCaptureAccumulator,
    ports: FiledObservationPersistencePorts,
    bucket_id: str,
    output_root: Path,
    dry_run: bool,
    effect_guard: FiledEffectGuard | None,
    events: FiledHistoryEventSink | None,
    pair_outcomes: dict[tuple[str, int], FiledCapturePairOutcome],
) -> None:
    """Store, in one pass after the last remote read, everything the sweep fetched."""
    if not dry_run and any(pair.captures for pair in fetched):
        await emit_filed_history_phase(events, FILED_HISTORY_PHASE_PERSISTENCE)
    for pair in fetched:
        reached_before = accumulator.reached_count
        captured_before = len(accumulator.observation_paths)
        for captured in pair.captures:
            await _absorb_filed_declaration_capture(
                captured,
                accumulator=accumulator,
                ports=ports,
                bucket_id=bucket_id,
                output_root=output_root,
                dry_run=dry_run,
                effect_guard=effect_guard,
                reports_unread=True,
            )
        outcome = pair_outcomes[pair.code, pair.year].model_copy(
            update={
                "reached_count": accumulator.reached_count - reached_before,
                "captured_count": len(accumulator.observation_paths) - captured_before,
            }
        )
        outcome.require_consistent()
        pair_outcomes[pair.code, pair.year] = outcome


async def _capture_filed_data_query_pairs(
    query_pairs: Sequence[tuple[str, int]],
    *,
    filed_data_port: FiledDataCapturePort,
    accumulator: FiledCaptureAccumulator,
    ports: FiledObservationPersistencePorts,
    bucket_id: str,
    output_root: Path,
    limit: int | None,
    dry_run: bool,
    failures: list[FiledDataCaptureFailureRow],
    pair_outcomes: dict[tuple[str, int], FiledCapturePairOutcome],
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    events: FiledHistoryEventSink | None = None,
    pair_completed: int = 0,
    pair_total: int | None = None,
    register_ledger: FiledRegisterLedgerPort | None = None,
    full: bool = False,
    read_held: bool = False,
    answered_since: datetime | None = None,
    cancelled: Callable[[], bool] | None = None,
    operation: PinnedAuthorityOperation,
) -> None:
    """Sweep the register once, fetch what it lists and Cadrumo lacks, then store everything in one pass.

    With ``register_ledger`` the sweep asks only what the ledger says is still
    to ask and a declaration already held is not fetched again; without it
    every pair is asked and every listed declaration is read. No local write
    happens between two requests to the AEAT.
    """
    if stop_requested(cancelled):
        # Asked to stop before the first request: every pair stays not attempted.
        return
    total = pair_total if pair_total is not None else len(query_pairs)
    await emit_filed_history_phase(events, FILED_HISTORY_PHASE_REGISTER_ACCESS)
    await emit_filed_history_phase(events, FILED_HISTORY_PHASE_PAIR_WALK)
    remembers = register_ledger is not None
    ledger = register_ledger.load() if register_ledger is not None else FiledRegisterLedger()
    moment, today = now(), today_madrid()
    held = _HeldReturns(ports, operation) if remembers and not (full or read_held) else None
    reading = FiledRegisterReading(ledger=ledger)
    sweep_needed = filed_register_sweep_needed(
        query_pairs, ledger, today=today, moment=moment, answered_since=answered_since, full=full
    )

    reported = pair_completed

    async def answered(completed: int, _planned: int) -> None:
        nonlocal reported
        reported = min(total, pair_completed + completed)
        await emit_filed_history_progress(
            events, completed=reported, total=total, unit_code=FILED_HISTORY_PAIR_PROGRESS_UNIT
        )

    async def every_pair_accounted() -> None:
        # Pairs answered from memory were not counted one by one.
        if reported < total and not stop_requested(cancelled):
            await emit_filed_history_progress(
                events, completed=total, total=total, unit_code=FILED_HISTORY_PAIR_PROGRESS_UNIT
            )

    def lists_something_new() -> bool:
        return any(
            held is None or held.to_fetch(row) for code, year in query_pairs for row in reading.answer(code, year).rows
        )

    receipts = FiledReceiptsReadAhead(ports.parser, operation=operation)
    fetch = partial(
        _fetch_pair_declarations,
        query_pairs,
        held=held,
        ports=ports,
        evidence_notices=accumulator.evidence_notices,
        limit=limit,
        dry_run=dry_run,
        failures=failures,
        effect_guard=effect_guard,
        events=events,
        pair_outcomes=pair_outcomes,
        cancelled=cancelled,
        receipts=receipts,
    )

    def asked(reading: FiledRegisterReading) -> Callable[[str, int], bool]:
        stored = reading.ledger.by_pair()

        def asked_pair(code: str, year: int) -> bool:
            known = stored.get((code, year))
            # What an earlier stage of this operation asked counts as asked by it.
            return (code, year) in reading.asked_now or (
                answered_since is not None and known is not None and known.asked_at >= answered_since
            )

        return asked_pair

    try:
        if sweep_needed or lists_something_new():
            async with filed_data_port.open_register(
                operation="live-expedientes-read",
                authority_operation=operation,
                effect_guard=effect_guard,
                on_session_write=on_session_write,
            ) as opened_register:
                if sweep_needed:
                    reading = await read_filed_register(
                        query_pairs,
                        ledger=ledger,
                        register=opened_register,
                        today=today,
                        moment=moment,
                        answered_since=answered_since,
                        answered_at=now,
                        full=full,
                        cancelled=cancelled,
                        on_answer=answered,
                    )
                await every_pair_accounted()
                # Nothing more can be read once the AEAT has ended the session.
                fetched = await fetch(
                    reading,
                    opened_register=opened_register,
                    session_ended=reading.session_ended,
                    asked=asked(reading),
                )
        else:
            await every_pair_accounted()
            fetched = await fetch(reading, opened_register=None, asked=asked(reading))
        if stop_requested(cancelled):
            # A sync asked to stop writes nothing: what it read is read again by the next run.
            return
        # What is still being read is read on its thread; the pass waits without holding the loop.
        await receipts.settle(cancelled=cancelled)
        if stop_requested(cancelled):
            return
        await _store_fetched_pairs(
            fetched,
            accumulator=accumulator,
            ports=replace(ports, parser=receipts),
            bucket_id=bucket_id,
            output_root=output_root,
            dry_run=dry_run,
            effect_guard=effect_guard,
            events=events,
            pair_outcomes=pair_outcomes,
        )
    finally:
        await receipts.abandon()
    if register_ledger is not None and reading.sweep is not None and not dry_run:
        await store_filed_register_ledger(register_ledger, reading.ledger, effect_guard=effect_guard)
    if reading.session_ended:
        raise LiveAeatSessionEndedError()


def _dry_run_bulk_filed_capture_report(
    *,
    output_root: Path,
    modelos: Sequence[str],
    year_from: int,
    year_to: int,
    accumulator: FiledCaptureAccumulator,
    failures: Sequence[FiledDataCaptureFailureRow],
    pair_outcomes: Sequence[FiledCapturePairOutcome],
) -> BulkFiledDataCaptureReport:
    """Project the read-only bulk result without reaching any persistence finalizer."""
    report = BulkFiledDataCaptureReport(
        output_root=str(output_root),
        modelos=tuple(modelos),
        year_from=year_from,
        year_to=year_to,
        failed_count=len(failures) + len(accumulator.unread_failures),
        pair_outcomes=tuple(pair_outcomes),
        **accumulator.capture_report_fields(),
        calculation_observation_count=0,
        calculation_observation_keys=(),
        failures=(*failures, *accumulator.unread_failures),
        recapture_notices=tuple(accumulator.recapture_notices),
        dry_run=True,
    )
    report.require_consistent()
    return report


def _persisted_bulk_filed_capture_report(
    *,
    output_root: Path,
    modelos: Sequence[str],
    year_from: int,
    year_to: int,
    accumulator: FiledCaptureAccumulator,
    failures: list[FiledDataCaptureFailureRow],
    bucket_id: str,
    sync_run_repository: SyncRunRecordRepositoryProtocol,
    ports: FiledObservationPersistencePorts,
    pair_outcomes: Sequence[FiledCapturePairOutcome],
    operation: PinnedAuthorityOperation,
) -> BulkFiledDataCaptureReport:
    """Finalize persisted observations, then record the completed sweep provenance."""
    finalization = finalize_filed_capture(
        tuple(accumulator.observations_for_calculation),
        justificante_csvs_by_observation=accumulator.justificante_csvs_by_observation,
        policy=FiledCaptureFailurePolicy.BEST_EFFORT,
        ports=ports,
        operation=operation,
    )
    calculation_observation_keys = finalization.calculation_observation_keys
    failures.extend(accumulator.unread_failures)
    failures.extend(finalization.failures)
    sync_run = record_sync_run(
        bucket_id=bucket_id,
        surface=SyncSurface.FILED_DECLARATIONS,
        resolved_scope=bounded_scope_description(tuple(modelos), suffix=f"{year_from}-{year_to}"),
        succeeded=not failures,
        coverage=coverage_of(accumulator),
        completed_at=now(),
        repository=sync_run_repository,
    )
    report = BulkFiledDataCaptureReport(
        output_root=str(output_root),
        modelos=tuple(modelos),
        year_from=year_from,
        year_to=year_to,
        failed_count=len(failures),
        pair_outcomes=tuple(pair_outcomes),
        sync_run_ref=sync_run_record_key(
            surface=sync_run.surface,
            bucket_event_id=sync_run.bucket_event_id,
        ),
        **accumulator.capture_report_fields(),
        calculation_observation_count=len(calculation_observation_keys),
        calculation_observation_keys=tuple(calculation_observation_keys),
        failures=tuple(failures),
        skipped_casillas=finalization.skipped_casillas,
        recapture_notices=tuple(accumulator.recapture_notices),
    )
    report.require_consistent()
    return report


async def _announce_bulk_capture_plan(
    *,
    query_pairs: Sequence[tuple[str, int]],
    failures: Sequence[FiledDataCaptureFailureRow],
    events: FiledHistoryEventSink | None,
) -> int:
    """Publish initial pair progress and local refusal rows in walk order."""
    pair_total = len(query_pairs) + len(failures)
    if pair_total:
        await emit_filed_history_progress(
            events,
            completed=0,
            total=pair_total,
            unit_code=FILED_HISTORY_PAIR_PROGRESS_UNIT,
        )
    for _failure in failures:
        await emit_filed_history_refusal(events, FILED_HISTORY_PAIR_REFUSAL_CODE)
    if failures:
        await emit_filed_history_progress(
            events,
            completed=len(failures),
            total=pair_total,
            unit_code=FILED_HISTORY_PAIR_PROGRESS_UNIT,
        )
    return pair_total


def _require_bulk_capture_dependencies(
    *,
    dry_run: bool,
    sync_run_repository: SyncRunRecordRepositoryProtocol | None,
) -> str:
    """Validate persistence authority before resolving the active bucket."""
    if not dry_run and sync_run_repository is None:
        raise LiveApplicationInputError(
            translated_message="application.live.filed_data.errors.sync_run_repository_required",
            context={"dry_run": dry_run, "sync_run_repository_present": False},
        )
    return require_active_bucket_id()


async def _settle_bulk_filed_capture_report(
    *,
    output_root: Path,
    modelos: tuple[str, ...],
    year_from: int,
    year_to: int,
    accumulator: FiledCaptureAccumulator,
    failures: list[FiledDataCaptureFailureRow],
    pair_outcomes: tuple[FiledCapturePairOutcome, ...],
    dry_run: bool,
    sync_run_repository: SyncRunRecordRepositoryProtocol | None,
    bucket_id: str,
    ports: FiledObservationPersistencePorts,
    events: FiledHistoryEventSink | None,
    effect_guard: FiledEffectGuard | None,
    operation: PinnedAuthorityOperation,
) -> BulkFiledDataCaptureReport:
    """Settle preview directly, or finalize and persist the completed-run evidence."""
    if dry_run:
        return _dry_run_bulk_filed_capture_report(
            output_root=output_root,
            modelos=modelos,
            year_from=year_from,
            year_to=year_to,
            accumulator=accumulator,
            failures=failures,
            pair_outcomes=pair_outcomes,
        )
    if sync_run_repository is None:
        raise LiveApplicationInputError(
            translated_message="application.live.filed_data.errors.sync_run_repository_required",
            context={"dry_run": dry_run, "sync_run_repository_present": False},
        )
    await emit_filed_history_phase(events, FILED_HISTORY_PHASE_FINALIZATION)
    await emit_filed_history_phase(events, FILED_HISTORY_PHASE_PROVENANCE)
    if effect_guard is not None:
        async with effect_guard():
            return _persisted_bulk_filed_capture_report(
                output_root=output_root,
                modelos=modelos,
                year_from=year_from,
                year_to=year_to,
                accumulator=accumulator,
                failures=failures,
                bucket_id=bucket_id,
                sync_run_repository=sync_run_repository,
                ports=ports,
                pair_outcomes=pair_outcomes,
                operation=operation,
            )
    return _persisted_bulk_filed_capture_report(
        output_root=output_root,
        modelos=modelos,
        year_from=year_from,
        year_to=year_to,
        accumulator=accumulator,
        failures=failures,
        bucket_id=bucket_id,
        sync_run_repository=sync_run_repository,
        ports=ports,
        pair_outcomes=pair_outcomes,
        operation=operation,
    )


def _exact_pairs_scope(pairs: Sequence[tuple[str, int]]) -> tuple[tuple[str, ...], int, int]:
    """Derive the report scope from exact pairs: modelos in first-seen order and the year span."""
    if not pairs:
        raise ValueError("filed bulk capture requires at least one modelo/year pair")
    if len(set(pairs)) != len(pairs):
        raise ValueError("filed bulk capture requires unique modelo/year coordinates")
    years = [year for _code, year in pairs]
    return tuple(dict.fromkeys(code for code, _year in pairs)), min(years), max(years)


def _bulk_capture_scope(
    *,
    year_from: int | None,
    year_to: int | None,
    modelos: tuple[str, ...] | None,
    pairs: Sequence[tuple[str, int]] | None,
    operation: PinnedAuthorityOperation,
) -> tuple[tuple[str, ...], int, int]:
    """Resolve the report scope: modelos, first year and last year.

    An exact ``pairs`` sequence replaces the modelo list and year range.
    """
    if pairs is not None:
        if modelos is not None or year_from is not None or year_to is not None:
            raise ValueError("filed bulk capture takes either exact pairs or modelos with a year range")
        return _exact_pairs_scope(pairs)
    if year_from is None or year_to is None:
        raise ValueError("filed bulk capture requires a year range when no exact pairs are given")
    resolved_modelos = modelos if modelos is not None else operation.modelo_ids()
    if len(set(resolved_modelos)) != len(resolved_modelos):
        raise ValueError("filed bulk capture requires unique modelo/year coordinates")
    return resolved_modelos, year_from, year_to


def _unattempted_pair_outcomes(
    modelos: tuple[str, ...], *, year_from: int, year_to: int
) -> dict[tuple[str, int], FiledCapturePairOutcome]:
    """Account every pair of the report span as not yet attempted, newest year first."""
    return {
        (code, year): FiledCapturePairOutcome(
            modelo=code,
            year=year,
            walk_attempted=False,
            walk_completed=False,
            row_count=0,
            reached_count=0,
            captured_count=0,
        )
        for code in modelos
        for year in range(year_to, year_from - 1, -1)
    }


def _plan_bulk_capture_queries(
    modelos: tuple[str, ...],
    *,
    year_from: int,
    year_to: int,
    pairs: Sequence[tuple[str, int]] | None,
    operation: PinnedAuthorityOperation,
) -> tuple[list[tuple[str, int]], list[FiledDataCaptureFailureRow]]:
    """Plan the exact pairs when given, otherwise the modelos-by-years rectangle."""
    if pairs is not None:
        return plan_filed_capture_pair_queries(pairs, operation=operation)
    return plan_filed_capture_queries(modelos, year_from=year_from, year_to=year_to, operation=operation)


async def capture_filed_data_bulk(
    *,
    filed_data_port: FiledDataCapturePort,
    output_root: Path,
    ports: FiledObservationPersistencePorts,
    year_from: int | None = None,
    year_to: int | None = None,
    modelos: tuple[str, ...] | None = None,
    pairs: Sequence[tuple[str, int]] | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    sync_run_repository: SyncRunRecordRepositoryProtocol | None = None,
    events: FiledHistoryEventSink | None = None,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    full: bool = False,
    read_held: bool = False,
    answered_since: datetime | None = None,
    cancelled: Callable[[], bool] | None = None,
    operation: PinnedAuthorityOperation,
) -> BulkFiledDataCaptureReport:
    """Capture filed declarations across a year range and return a :class:`BulkFiledDataCaptureReport`.

    Unsupported modelo/year pairs are recorded as failures before live contact.
    Supported pairs share one authenticated register session and then follow the
    same persistence, justificante enrolment, and calculation-observation path as
    :func:`capture_filed_data`.

    Args:
        year_from: First filing year to query; required unless ``pairs`` is given.
        year_to: Last filing year to query; required unless ``pairs`` is given.
        output_root: Root the captured observations and artefacts persist under.
        ports: Composed filed-observation persistence and transformation ports.
        modelos: Modelo codes to walk; every registry modelo when omitted.
        pairs: Exact ``(modelo, year)`` pairs to query, in the given order,
            instead of the modelos-by-years rectangle. Exclusive with
            ``modelos``, ``year_from`` and ``year_to``. The report's modelos
            and year span are derived from the pairs; its pair accounting
            still lists the whole span, and pairs outside ``pairs`` stay
            unattempted rather than reading as empty.
        limit: Cap on captured observations; unbounded when omitted.
        filed_data_port: Composed register acquisition capability. Its outer
            implementation owns session and browser lifecycles.
        dry_run: Preview the sweep. AEAT is still read and the divergence set
            the upsert would introduce is still computed, but nothing is
            written: no observation persisted, no justificante evidence
            enrolled, no calculation observation finalized. The report carries
            ``dry_run=True`` and the divergences as its primary result.
        sync_run_repository: Persistence port for the completed-run provenance
            record. Required for a non-preview capture that reaches a supported
            query pair; the outer entrypoint composes the concrete adapter.
        operation: Generation-pinned authority operation.
        events: Optional operation event emitter. The composed filed-history
            pull supplies it to publish phase, safe unit-count, and refusal-scope
            facts at the canonical workflow boundaries.
        effect_guard: Optional authorization fence around each local persisted effect.
        on_session_write: Record a provider session write in the operation receipt.
        read_held: Read again the declarations already held, without asking the register again.
        answered_since: When the operation this capture is a stage of began: what an
            earlier stage of it asked the register is not asked again.
        full: Ask every pair and read every declaration whatever is remembered.
        cancelled: Whether the caller wants the sweep to stop between two
            requests; what was read stands and the rest is reported as not asked.
    """
    if year_from is not None and year_to is not None and year_from > year_to:
        raise LiveApplicationInputError(
            translated_message="live.errors.year_range_invalid",
        )
    resolved_modelos, year_from, year_to = _bulk_capture_scope(
        year_from=year_from,
        year_to=year_to,
        modelos=modelos,
        pairs=pairs,
        operation=operation,
    )
    accumulator = FiledCaptureAccumulator(operation=operation)
    pair_outcomes = _unattempted_pair_outcomes(resolved_modelos, year_from=year_from, year_to=year_to)
    query_pairs, failures = _plan_bulk_capture_queries(
        resolved_modelos, year_from=year_from, year_to=year_to, pairs=pairs, operation=operation
    )
    pair_total = await _announce_bulk_capture_plan(
        query_pairs=query_pairs,
        failures=failures,
        events=events,
    )

    if not query_pairs:
        return _empty_bulk_filed_capture_report(
            output_root=output_root,
            modelos=resolved_modelos,
            year_from=year_from,
            year_to=year_to,
            failures=failures,
            pair_outcomes=tuple(pair_outcomes.values()),
            dry_run=dry_run,
        )

    bucket_id = _require_bulk_capture_dependencies(
        dry_run=dry_run,
        sync_run_repository=sync_run_repository,
    )

    await _capture_filed_data_query_pairs(
        query_pairs,
        operation=operation,
        filed_data_port=filed_data_port,
        accumulator=accumulator,
        ports=ports,
        bucket_id=bucket_id,
        output_root=output_root,
        limit=limit,
        dry_run=dry_run,
        failures=failures,
        effect_guard=effect_guard,
        on_session_write=on_session_write,
        events=events,
        pair_completed=len(failures),
        pair_total=pair_total,
        pair_outcomes=pair_outcomes,
        register_ledger=ports.register_ledger,
        full=full,
        read_held=read_held,
        answered_since=answered_since,
        cancelled=cancelled,
    )
    if stop_requested(cancelled):
        return _empty_bulk_filed_capture_report(
            output_root=output_root,
            modelos=resolved_modelos,
            year_from=year_from,
            year_to=year_to,
            failures=failures,
            pair_outcomes=tuple(pair_outcomes.values()),
            dry_run=dry_run,
        )

    return await _settle_bulk_filed_capture_report(
        output_root=output_root,
        modelos=resolved_modelos,
        year_from=year_from,
        year_to=year_to,
        accumulator=accumulator,
        failures=failures,
        pair_outcomes=tuple(pair_outcomes.values()),
        dry_run=dry_run,
        sync_run_repository=sync_run_repository,
        bucket_id=bucket_id,
        ports=ports,
        events=events,
        effect_guard=effect_guard,
        operation=operation,
    )


async def capture_source_filed_data(
    *,
    filed_data_port: FiledDataCapturePort,
    modelo: str,
    year: int,
    period: Period,
    output_root: Path,
    ports: FiledObservationPersistencePorts,
    effect_guard: FiledEffectGuard | None = None,
    on_session_write: SessionWriteReporter | None = None,
    operation: PinnedAuthorityOperation,
) -> SourceFiledDataCaptureReport:
    """Capture source observations and return a :class:`SourceFiledDataCaptureReport`.

    The source relationships are selected from the immutable bundled authority.
    Caller-controlled registry and source roots are deliberately not accepted:
    live evidence capture must use the same validated legal snapshot as filing.
    """
    revision = operation.snapshot(
        modelo,
        filing_year=year,
        period=period.registry_token,
    ).revision
    accumulator = FiledCaptureAccumulator(operation=operation)
    seen: set[tuple[str, int, str, str]] = set()
    bucket_id = require_active_bucket_id()

    if effect_guard is None:
        observations = await filed_data_port.capture_source_observations(
            revision,
            filing_year=year,
            period=period,
            artefact_sink=ports.observation_persistence.persist_artefact,
            operation="live-filed-read",
            authority_operation=operation,
        )
    else:
        deferred = await filed_data_port.capture_source_observations_deferred(
            revision,
            filing_year=year,
            period=period,
            operation="live-filed-read",
            authority_operation=operation,
            effect_guard=effect_guard,
            on_session_write=on_session_write,
        )
        async with effect_guard():
            observations = deferred.persist_artefacts(ports.observation_persistence.persist_artefact)
            for observation in observations:
                key = (
                    observation.modelo,
                    observation.ejercicio,
                    observation.period.registry_token,
                    observation.expediente_id,
                )
                if key in seen:
                    continue
                seen.add(key)
                accumulator.absorb(observation, ports=ports, bucket_id=bucket_id, output_root=output_root)
    if effect_guard is None:
        for observation in observations:
            key = (
                observation.modelo,
                observation.ejercicio,
                observation.period.registry_token,
                observation.expediente_id,
            )
            if key in seen:
                continue
            seen.add(key)
            accumulator.absorb(observation, ports=ports, bucket_id=bucket_id, output_root=output_root)

    if effect_guard is None:
        finalization = finalize_filed_capture(
            tuple(accumulator.observations_for_calculation),
            justificante_csvs_by_observation=accumulator.justificante_csvs_by_observation,
            policy=FiledCaptureFailurePolicy.FAIL_FAST,
            ports=ports,
            operation=operation,
        )
    else:
        async with effect_guard():
            finalization = finalize_filed_capture(
                tuple(accumulator.observations_for_calculation),
                justificante_csvs_by_observation=accumulator.justificante_csvs_by_observation,
                policy=FiledCaptureFailurePolicy.FAIL_FAST,
                ports=ports,
                operation=operation,
            )
    calculation_observation_keys = finalization.calculation_observation_keys

    return SourceFiledDataCaptureReport(
        output_root=str(output_root),
        target_modelo=modelo,
        target_year=year,
        target_period=period,
        **accumulator.capture_report_fields(),
        calculation_observation_count=len(calculation_observation_keys),
        calculation_observation_keys=tuple(calculation_observation_keys),
    )
