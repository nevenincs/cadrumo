"""Registered local read of the per-area AEAT sync standing.

Core type: :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.

`live.sync.status` answers, for census, filed declarations, expedientes,
notifications, the IVA wallet, Borrador 100 and identity checks, whether the
profile never brought the area, holds a capture still inside its horizon, holds
one that may be out of date, or could not be read. It reads stored captures
only: it contacts no AEAT service and writes nothing, and it composes only the
stores each area needs.

Beside the areas it serves the scope a run reads: the Modelo 303 declaration
the IVA wallet read targets, which identity checks AEAT serves to the profile's
sign-in method, the read notifications whose documents are not yet held, and
what a person may choose to bring: the areas, and for filed declarations the
years and the modelos the capture can take.

The profile's own tax number is resolved here, in the worker, from the profile
record. No frontend supplies it, and it never reaches the result.
Filed declarations are read as
:class:`~cadrumo.domain.modelos.filing_record.ModeloRecord` values.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Final
from uuid import UUID

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import RefusalError

from ...core.auth_provider import AuthProviderKind
from ...core.bucket_pointer import require_active_bucket_id
from ...core.identity.bucket import BucketId
from ...core.identity_check_verdict import IdentityCheckVerdict
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operations import OperationEffect
from ...core.time.clock import MADRID_TZ, now
from ...domain.calculations.registry.authority_store import GenerationAnswerMemo, unretained_authority_loads
from ...domain.calculations.registry.capture_scope import declares_previous_filing_reads, published_capture_scope
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.deadlines.errors import DeadlineError
from ..ledger.read_access import resolve_ledger_request_read_access
from ..live.borrador_100_import import borrador_import_years
from ..live.filed_capture_queries import filed_capture_modelos
from ..live.filed_history_discovery import filed_history_default_first_year
from ..live.iva_wallet_target import next_iva_wallet_target
from ..live.live_operation_execution import (
    publish_live_read_report,
    require_exact_profile_worker,
    require_live_executor_identity,
)
from ..live.live_operation_registration import build_live_operation_definition
from ..live.notification_ports import RemoteNotification, notified_by_access
from ..live.verify import VerifySurface
from ..live.verify_capture_operation import UNSERVED_VERIFY_SURFACES
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.second_process_read import reads_in_serving_process
from ..overview.calendar_evidence_sources import is_active_aeat_filing_status
from ..persistence_errors import PersistenceDegradationError
from ..user_profile.access_errors import ProfileAccessRefusedError
from ..user_profile.censal_readback import CENSAL_CAPTURE_HISTORY
from ..workbench_generation_calendar import project_calendar_aeat_filing_evidence
from .workspace import (
    AeatSyncIdentityCheck,
    AeatSyncIdentityCheckUnavailability,
    AeatSyncIdentityCheckV1,
    AeatSyncIvaWalletTargetV1,
    AeatSyncNotificationDocumentV1,
    AeatSyncRefusedSnapshotV1,
    AeatSyncSelectionScopeV1,
    AeatSyncStatusArea,
    AeatSyncStatusV1,
)
from .workspace_reader import (
    AeatSyncAreaAttempt,
    AeatSyncExpedientesCapture,
    AeatSyncNotificationsCapture,
    AeatSyncStatusSources,
    read_aeat_sync_status,
)

if TYPE_CHECKING:
    from ...core.filing_year import FilingYear
    from ...core.identifier_grammar import NamespacedId
    from ...core.time.utc import UtcInstant
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.deadlines.models import TaxpayerProfile
    from ...domain.modelos.filing_record import ModeloRecord
    from ...domain.modelos.work_unit import WorkUnit
    from ..live.borrador_100 import Borrador100RefusedSnapshot, Borrador100Snapshot, Borrador100SnapshotReading
    from ..live.expedientes import PersistedExpedientesSnapshot
    from ..live.filed_register_ledger import FiledRegisterStoredAnswer
    from ..live.notifications import PersistedNotificationsSnapshot
    from ..live.verify import VerifyObservation
    from ..overview.evidence import AeatCalendarEvidenceSources, CalendarEvidenceReadOutcome
    from ..user_profile.censal_observation import CensalObservation

LIVE_SYNC_STATUS_DEFINITION_ID: Final = "live.sync.status"
_PHASES: Final = ("sync-status.read", "sync-status.result")

_STORE_UNREADABLE: Final[NamespacedId] = "aeat_sync.status.store_unreadable"
_CENSUS_HISTORY_UNREADABLE: Final[NamespacedId] = "aeat_sync.status.census_history_unreadable"
"""A stored record that might hold the newest census cannot be read; reading the census again replaces it."""
_TAX_ID_MISSING: Final[NamespacedId] = "aeat_sync.status.profile_tax_id_missing"
"""The profile declares no tax number, so evidence cannot be scoped to it."""

_SELECTABLE_AREAS: Final = tuple(area for area in AeatSyncStatusArea if area is not AeatSyncStatusArea.BORRADOR_100)
"""The areas a run reads from AEAT; Borrador 100 has no AEAT read and is imported from a file."""

_STORE_READ_FAILURES: Final = (PersistenceDegradationError, LookupError, OSError, ValueError)
"""Failures that mean one store could not provide its data.

Access refusals, custody and transport refusals, and any other registered error
keep their meaning: they are re-raised before this applies, never read as an
unavailable area.
"""


class AeatSyncStatusRequest(CredentialFreeOperationRequest):
    """Read the per-area sync standing of one exact profile."""

    profile_id: UUID


class AeatSyncStatusResultV1(BaseModel):
    """The per-area sync standing, bound to the profile it was read for."""

    model_config = STRICT_FROZEN_CONFIG
    bucket_id: BucketId
    status: AeatSyncStatusV1


@dataclass(frozen=True, slots=True)
class AeatSyncStatusPorts:
    """Lazy readers over the exact profile's stored captures, one per store.

    Each reader opens only its own store, so a store one area needs is not
    opened for another, and one unreadable store refuses only its areas.
    """

    profile_tax_id: Callable[[], str | None]
    filings: Callable[[], tuple[ModeloRecord, ...]]
    drafts: Callable[[], tuple[WorkUnit, ...]]
    census_observation: Callable[[], CensalObservation | None]
    calendar_aeat_reader: Callable[[], CalendarEvidenceReadOutcome[AeatCalendarEvidenceSources]]
    filed_attempt: Callable[[], AeatSyncAreaAttempt | None]
    latest_notifications: Callable[[], PersistedNotificationsSnapshot | None]
    iva_wallet_captured_at: Callable[[], UtcInstant | None]
    borrador_snapshots: Callable[[], Borrador100SnapshotReading | None]
    verify_observations: Callable[[str], tuple[VerifyObservation, ...]]
    latest_expedientes: Callable[[], PersistedExpedientesSnapshot | None]
    held_notification_documents: Callable[[], frozenset[str]]
    """The certificados whose documents the profile already holds."""
    filed_register_answers: Callable[[], tuple[FiledRegisterStoredAnswer, ...]]
    """The modelo and year pairs the stored register reading holds an answer for."""
    auth_provider: Callable[[], AuthProviderKind | None]
    """The AEAT sign-in method the profile declares, or ``None`` when it declares none."""
    taxpayer_profile: Callable[[date], TaxpayerProfile]
    """The profile's facts in force on a civil date, as the deadline engine reads them."""


AeatSyncStatusPortsFactory = Callable[[str, "PinnedAuthorityOperation"], AeatSyncStatusPorts]
"""Bind the readers to one exact profile bucket and the operation's pinned authority."""


def _offered_filed_years(
    known: Iterable[int], *, first_asked_by_default: int, this_year: int
) -> tuple[FilingYear, ...]:
    """Return every year a filed-declarations run may take, oldest first.

    The years come from what the profile holds and the stored register reading
    knows, and reach the present. No year is left out for where it lies: a year
    older than the first one a run asks by default is offered as soon as
    anything is known of it, with every year since.
    """
    held = tuple(known)
    return tuple(range(min((*held, first_asked_by_default)), max((*held, this_year)) + 1))


def _require_bucket(bucket_id: str, *stored: str) -> None:
    """Refuse a stored capture that belongs to another profile."""
    if any(owner != bucket_id for owner in stored):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def _is_unread(row: RemoteNotification) -> bool:
    """Whether AEAT shows a message as not read.

    AEAT leaves the read mark empty on a notification that waits to be opened
    and on one it served by public notice, and neither has been read. A plain
    communication with an empty mark claims nothing.
    """
    return row.leida is False or (row.leida is None and notified_by_access(row.tipo))


def _notification_capture(snapshot: PersistedNotificationsSnapshot | None) -> AeatSyncNotificationsCapture | None:
    """Project the stored notification capture into its status counts."""
    if snapshot is None:
        return None
    return AeatSyncNotificationsCapture(
        captured_at=snapshot.captured_at,
        unread_count=sum(1 for row in snapshot.rows if _is_unread(row)),
    )


def _register_listed(answers: Iterable[FiledRegisterStoredAnswer]) -> dict[tuple[str, int, str], UtcInstant]:
    """Index each return the register lists as filed by when it was asked.

    The stored figures cannot stand for this list: a return held as documents
    only, because no figures could be read from it, has none.
    """
    return {
        (row.modelo, row.ejercicio, row.period.registry_token): stored.asked_at
        for stored in answers
        for row in stored.answer.rows
        if is_active_aeat_filing_status(row.estado)
    }


def _documents_to_bring(
    snapshot: PersistedNotificationsSnapshot | None, held: frozenset[str]
) -> tuple[AeatSyncNotificationDocumentV1, ...]:
    """Name each notification the stored capture shows as read whose document is not held.

    A row whose read state the capture did not establish, or that AEAT shows
    unread, is never served: fetching its document could count as receiving it.
    """
    if snapshot is None:
        return ()
    wanted: dict[str, AeatSyncNotificationDocumentV1] = {}
    for row in snapshot.rows:
        if row.leida is True and row.certificado_id not in held:
            wanted.setdefault(row.certificado_id, AeatSyncNotificationDocumentV1(certificado_id=row.certificado_id))
    return tuple(wanted.values())


def _expedientes_capture(snapshot: PersistedExpedientesSnapshot | None) -> AeatSyncExpedientesCapture | None:
    """Project the newest stored expedientes capture into its status count."""
    if snapshot is None:
        return None
    return AeatSyncExpedientesCapture(captured_at=snapshot.captured_at, declaration_count=len(snapshot.declarations))


def identity_check_availability(provider: AuthProviderKind | None) -> tuple[AeatSyncIdentityCheckV1, ...]:
    """Say, per identity check, whether AEAT serves it to the profile's sign-in method.

    A check the capture refuses before any browser starts is served as
    unavailable with the reason that holds for the declared method, so a
    frontend skips it instead of running it to a refusal.
    """
    checks: list[AeatSyncIdentityCheckV1] = []
    for check in AeatSyncIdentityCheck:
        reason = None
        if VerifySurface(check.value) in UNSERVED_VERIFY_SURFACES:
            reason = (
                AeatSyncIdentityCheckUnavailability.NOT_SUPPORTED
                if provider is AuthProviderKind.CERTIFICATE
                else AeatSyncIdentityCheckUnavailability.CERTIFICATE_SIGN_IN_REQUIRED
            )
        checks.append(AeatSyncIdentityCheckV1(check=check, unavailable=reason))
    return tuple(checks)


def _mark_tax_id_missing(unreadable: dict[AeatSyncStatusArea, NamespacedId], tax_id: str | None) -> None:
    """Name the tax-number areas unreadable for a missing tax number, keeping a store failure's reason."""
    if tax_id is None:
        unreadable.setdefault(AeatSyncStatusArea.FILED_DECLARATIONS, _TAX_ID_MISSING)
        unreadable.setdefault(AeatSyncStatusArea.IDENTITY_CHECKS, _TAX_ID_MISSING)


def _refused_snapshot_rows(
    refused: tuple[Borrador100RefusedSnapshot, ...],
) -> tuple[AeatSyncRefusedSnapshotV1, ...]:
    """Project each refused Borrador 100 snapshot, ordered by snapshot id."""
    return tuple(
        sorted(
            (AeatSyncRefusedSnapshotV1(snapshot_id=item.snapshot.snapshot_id, reason=item.reason) for item in refused),
            key=lambda item: item.snapshot_id,
        )
    )


def _split_borrador_reading(
    reading: Borrador100SnapshotReading | None,
) -> tuple[tuple[Borrador100Snapshot, ...], tuple[Borrador100RefusedSnapshot, ...]]:
    """Return the readable and refused snapshots; no reading holds neither."""
    if reading is None:
        return (), ()
    return reading.readable, reading.refused


def _latest_identity_check(observations: tuple[VerifyObservation, ...]) -> UtcInstant | None:
    """An unknown verdict got no answer and cannot establish a captured check."""
    return max(
        (
            observation.checked_at
            for observation in observations
            if observation.verdict is not IdentityCheckVerdict.UNKNOWN
        ),
        default=None,
    )


def _require_borrador_bucket(
    bucket_id: str,
    readable: tuple[Borrador100Snapshot, ...],
    refused: tuple[Borrador100RefusedSnapshot, ...],
) -> None:
    """Refuse a readable or refused Borrador 100 snapshot that belongs to another profile."""
    _require_bucket(
        bucket_id,
        *(snapshot.bucket_id for snapshot in readable),
        *(item.snapshot.bucket_id for item in refused),
    )


def _latest_borrador_import(readable: tuple[Borrador100Snapshot, ...]) -> UtcInstant | None:
    """The newest capture instant among the readable snapshots, if any."""
    return max((snapshot.captured_at for snapshot in readable), default=None)


def _outdated_borrador_count(reading: Borrador100SnapshotReading | None) -> int:
    """The stored snapshots a reading counts as outdated; no reading counts none."""
    return 0 if reading is None else reading.outdated_stored_snapshots


_DECLARES_SOURCE_READS: Final = GenerationAnswerMemo[tuple[str, int, str], bool]()


def _recorded_answers(
    answers: Mapping[tuple[str, int, str], bool], keys: tuple[tuple[str, int, str], ...]
) -> dict[tuple[str, int, str], bool]:
    return {key: answers[key] for key in keys if key in answers}


def _source_read_declarations(
    operation: PinnedAuthorityOperation,
) -> Callable[[tuple[tuple[str, int, str], ...]], frozenset[tuple[str, int, str]]]:
    """Answer which declaration coordinates have a pinned revision that reads earlier filings.

    The same filing-grade snapshot the source capture selects is asked here, so
    the read is offered exactly where that capture has dependencies to read. A
    declaration the registry selects no filing-grade revision for is offered
    none: its source capture would be refused the same way. The answer depends
    only on the registry coordinate, so it is read from the capture scope the
    generation publishes, and derived once per generation only for a
    coordinate that scope does not hold.
    """

    def declaring(keys: tuple[tuple[str, int, str], ...]) -> frozenset[tuple[str, int, str]]:
        published = published_capture_scope(operation)
        found: dict[tuple[str, int, str], bool] = (
            {} if published is None else _recorded_answers(published.previous_filing_reads, keys)
        )
        unswept = tuple(key for key in keys if key not in found)
        if unswept:
            found.update(
                _DECLARES_SOURCE_READS.answers(
                    operation.reader,
                    operation.generation,
                    unswept,
                    lambda key: declares_previous_filing_reads(operation, *key),
                )
            )
        return frozenset(key for key, declares in found.items() if declares)

    return declaring


def load_aeat_sync_status(
    ports: AeatSyncStatusPorts,
    *,
    bucket_id: str,
    observed_at: UtcInstant,
    operation: PinnedAuthorityOperation,
) -> AeatSyncStatusResultV1:
    """Read each store once and judge every area, naming the areas a store failed to serve.

    The registry answers this read needs are derived once per generation, so
    after the first read it touches only a few components. That first read
    visits most of the registry; doing it without retaining what it decodes
    lets its derivations share their components while the shared budget keeps
    serving the operations whose working set it holds.
    """
    with unretained_authority_loads(operation.reader):
        return _load_aeat_sync_status(ports, bucket_id=bucket_id, observed_at=observed_at, operation=operation)


def _load_aeat_sync_status(
    ports: AeatSyncStatusPorts,
    *,
    bucket_id: str,
    observed_at: UtcInstant,
    operation: PinnedAuthorityOperation,
) -> AeatSyncStatusResultV1:
    unreadable: dict[AeatSyncStatusArea, NamespacedId] = {}

    def guarded[T](areas: tuple[AeatSyncStatusArea, ...], read: Callable[[], T], fallback: T) -> T:
        try:
            return read()
        except (ProfileAccessRefusedError, AutomationCustodyError, RefusalError):
            raise
        except _STORE_READ_FAILURES as error:
            refusal = _STORE_UNREADABLE
            if isinstance(error, PersistenceDegradationError) and error.operation == CENSAL_CAPTURE_HISTORY:
                refusal = _CENSUS_HISTORY_UNREADABLE
            unreadable.update(dict.fromkeys(areas, refusal))
            return fallback

    tax_areas = (AeatSyncStatusArea.FILED_DECLARATIONS, AeatSyncStatusArea.IDENTITY_CHECKS)
    tax_id = guarded(tax_areas, ports.profile_tax_id, None)
    _mark_tax_id_missing(unreadable, tax_id)

    filed_areas = (AeatSyncStatusArea.FILED_DECLARATIONS,)
    census = guarded((AeatSyncStatusArea.CENSUS,), ports.census_observation, None)
    filings = guarded(filed_areas, ports.filings, ())
    drafts = guarded(filed_areas, ports.drafts, ())
    _require_bucket(bucket_id, *(record.bucket_id for record in filings), *(unit.bucket_id for unit in drafts))
    evidence = (
        None
        if AeatSyncStatusArea.FILED_DECLARATIONS in unreadable
        else guarded(
            filed_areas,
            lambda: project_calendar_aeat_filing_evidence(ports.calendar_aeat_reader(), expected_tax_id=tax_id),
            None,
        )
    )
    register_answers = guarded(filed_areas, ports.filed_register_answers, ())
    notifications = guarded((AeatSyncStatusArea.NOTIFICATIONS,), ports.latest_notifications, None)
    if notifications is not None:
        _require_bucket(bucket_id, notifications.bucket_id)
    held_documents = guarded((AeatSyncStatusArea.NOTIFICATIONS,), ports.held_notification_documents, None)
    expedientes = guarded((AeatSyncStatusArea.EXPEDIENTES,), ports.latest_expedientes, None)
    if expedientes is not None:
        _require_bucket(bucket_id, expedientes.bucket_id)
    borrador_reading = guarded((AeatSyncStatusArea.BORRADOR_100,), ports.borrador_snapshots, None)
    borrador, borrador_refused = _split_borrador_reading(borrador_reading)
    _require_borrador_bucket(bucket_id, borrador, borrador_refused)
    identity = (
        ()
        if tax_id is None
        else guarded((AeatSyncStatusArea.IDENTITY_CHECKS,), lambda: ports.verify_observations(tax_id), ())
    )
    _require_bucket(bucket_id, *(observation.bucket_id for observation in identity))

    sources = AeatSyncStatusSources(
        census_observation=census,
        filings=filings,
        drafts=drafts,
        filed_evidence=evidence,
        register_listed=_register_listed(register_answers),
        filed_attempt=guarded(filed_areas, ports.filed_attempt, None),
        notifications=_notification_capture(notifications),
        iva_wallet_captured_at=guarded((AeatSyncStatusArea.IVA_WALLET,), ports.iva_wallet_captured_at, None),
        borrador_imported_at=_latest_borrador_import(borrador),
        borrador_refused=_refused_snapshot_rows(borrador_refused),
        borrador_outdated=_outdated_borrador_count(borrador_reading),
        identity_checked_at=_latest_identity_check(identity),
        expedientes=_expedientes_capture(expedientes),
        unreadable=unreadable,
        declares_source_reads=_source_read_declarations(operation),
    )
    support = operation.supported_filing_years()
    provider = guarded((AeatSyncStatusArea.IDENTITY_CHECKS,), ports.auth_provider, None)
    today = observed_at.astimezone(MADRID_TZ).date()
    known = (
        *(stored.answer.pair for stored in register_answers),
        *((record.modelo, record.filing_year) for record in filings),
    )
    first_asked = filed_history_default_first_year(operation)
    filed_years = _offered_filed_years(
        (year for _modelo, year in known), first_asked_by_default=first_asked, this_year=today.year
    )
    # The wallet is read from the periodic IVA returns, so its years are the ones known of that modelo.
    iva_periodic = form_for_role("iva.periodic", authority=operation)
    wallet_years = _offered_filed_years(
        (year for modelo, year in known if modelo == iva_periodic),
        first_asked_by_default=first_asked,
        this_year=today.year,
    )

    def wallet_target() -> AeatSyncIvaWalletTargetV1 | None:
        try:
            target = next_iva_wallet_target(ports.taxpayer_profile(today), today=today, operation=operation)
        except DeadlineError:
            return None
        if target is None:
            return None
        return AeatSyncIvaWalletTargetV1(filing_year=target.filing_year, period=target.registry_token)

    return AeatSyncStatusResultV1(
        bucket_id=bucket_id,
        status=read_aeat_sync_status(
            observed_at=observed_at,
            sources=sources,
            filed_declaration_years=filed_years,
            iva_wallet_years=wallet_years,
            borrador_import_years=borrador_import_years(operation),
            iva_wallet_target=guarded((AeatSyncStatusArea.IVA_WALLET,), wallet_target, None),
            identity_checks=identity_check_availability(provider),
            # A store that cannot say which documents are held serves none, so
            # a document already in custody is never fetched again blind.
            notification_documents=() if held_documents is None else _documents_to_bring(notifications, held_documents),
            selection_scope=AeatSyncSelectionScopeV1(
                areas=_SELECTABLE_AREAS,
                filed_declaration_modelos=filed_capture_modelos(
                    sorted({support.projection_coordinate(year) for year in filed_years}), operation=operation
                ),
            ),
        ),
    )


# Its census readback opens the operation journal, whose index upkeep belongs to the process that writes it.
@reads_in_serving_process
class AeatSyncStatusExecutor:
    """Judge the sync areas in the authenticated profile worker, contacting nothing."""

    def __init__(self, ports_factory: AeatSyncStatusPortsFactory) -> None:
        """Retain the entrypoint-composed store readers."""
        self._ports_factory = ports_factory

    async def execute(self, request: OperationRequest[AeatSyncStatusRequest], context: OperationExecutorContext) -> str:
        """Store the status read as one no-effect report."""
        bucket_id = require_exact_profile_worker(
            request.payload.profile_id, request.subject_ref, active_bucket_id=require_active_bucket_id()
        )
        require_live_executor_identity(request, context, definition_id=LIVE_SYNC_STATUS_DEFINITION_ID)
        await context.events.phase(_PHASES[0])
        operation = context.authority_operation

        def read() -> AeatSyncStatusResultV1:
            return load_aeat_sync_status(
                self._ports_factory(bucket_id, operation),
                bucket_id=bucket_id,
                observed_at=now(),
                operation=operation,
            )

        result = await asyncio.to_thread(read)
        return await publish_live_read_report(
            context,
            result,
            result_phase=_PHASES[1],
            effect=OperationEffect.NONE,
            task_name="sync-status-result",
        )


def build_aeat_sync_status_definition(ports_factory: AeatSyncStatusPortsFactory) -> OperationDefinition:
    """Declare the no-effect, no-network exact-profile status read."""
    return build_live_operation_definition(
        person_act=OperationPersonAct.NONE,
        signs_in_to_aeat=False,
        definition_id=LIVE_SYNC_STATUS_DEFINITION_ID,
        request_type=AeatSyncStatusRequest,
        result_type=AeatSyncStatusResultV1,
        executor_type=AeatSyncStatusExecutor,
        build=lambda: AeatSyncStatusExecutor(ports_factory),
        phase_codes=_PHASES,
        capabilities=EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
    )


def resolve_aeat_sync_status_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require exact-profile whole-profile read access for the stored captures."""
    return resolve_ledger_request_read_access(
        request,
        context,
        definition_id=LIVE_SYNC_STATUS_DEFINITION_ID,
        request_type=AeatSyncStatusRequest,
    )


def build_aeat_sync_status_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the request and result schemas to whole-profile read access."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=AeatSyncStatusResultV1,
        access_resolver=resolve_aeat_sync_status_access,
    )


__all__ = [
    "LIVE_SYNC_STATUS_DEFINITION_ID",
    "AeatSyncStatusExecutor",
    "AeatSyncStatusPorts",
    "AeatSyncStatusPortsFactory",
    "AeatSyncStatusRequest",
    "AeatSyncStatusResultV1",
    "build_aeat_sync_status_definition",
    "build_aeat_sync_status_registration",
    "identity_check_availability",
    "load_aeat_sync_status",
    "resolve_aeat_sync_status_access",
]
