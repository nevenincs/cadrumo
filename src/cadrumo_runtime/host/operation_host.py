"""Lazy canonical operation composition within one immutable profile worker.

The worker serves its channels before any of this composition exists. The
production registry, its handlers and the pinned tax authority are imported
and built the first time an operation needs them, never to admit a worker or a
sign-in, so the modules below stay off the worker's startup path and every
heavier dependency is imported inside the method that first uses it. Once a
person is admitted, the worker composes them in the background under the same
lease; the sign-in has already been answered, and the person's first act joins
that composition instead of starting another.

Core types: :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta
from importlib import import_module
from threading import Event, Lock, RLock
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, JsonValue

from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.application.operations.drain import OperationDrainResult
from cadrumo.application.operations.errors import OperationIdempotencyKeySpentError, OperationSubjectBusyError
from cadrumo.application.operations.frontend_requests import (
    OperationObservationRequestV1,
    OperationObservationResultV1,
    OperationResultProjectionRequestV1,
    OperationReviewProjectionRequestV1,
)
from cadrumo.application.operations.models import (
    OperationId,
    OperationIdentity,
    OperationRequest,
    OperationStoredInvocation,
    new_operation_id,
)
from cadrumo.application.operations.operation_family_modules import (
    ENTRYPOINT_COMPOSITION_MODULES,
    OPERATION_FAMILY_MODULES,
)
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot
from cadrumo.application.operations.secret_reply import OperationSecretReplies
from cadrumo.application.operations.secret_submission import OperationSecretRequirement, zeroize_secret_buffer
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.async_cleanup import await_cancellation_complete
from cadrumo.core.config import override_settings
from cadrumo.core.deferred_models import DeferredModels, build_deferred_models
from cadrumo.core.diagnostic_log import diagnostic_error_fields, diagnostic_event
from cadrumo.core.logging import get_logger
from cadrumo.core.operations import OperationDurability, OperationEffect, OperationLifecycle
from cadrumo.core.request_faults import registered_error_fault
from cadrumo.core.startup_phase_log import startup_phase
from cadrumo.core.time.clock import now
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.automation_codes import AutomationCustodyCode, AutomationCustodyError
from cadrumo_client.contracts.operation_access import (
    OperationManagementRequest,
)
from cadrumo_client.contracts.projection_pages import (
    PROJECTION_DOCUMENT_MAX_BYTES,
    EncodedProjectionDocument,
    ProjectionPage,
    ProjectionPageRequest,
    encode_projection_document,
    project_encoded_page,
)

from .first_operation_models import imported_models
from .operation_input_admission import submit_financial_input, submit_payload
from .operation_progress_reporter import OperationProgressReporter
from .operation_projection_documents import PagedDelivery, projection_document, projection_target
from .operation_review_management import manage_operation
from .operation_settlement import (
    UnknownStateOperation,
    refuse_unknown_state_conflict,
    refuse_unknown_state_operation,
    settle_lapsed_operations,
    settlement,
    verify_inventory,
)
from .worker_request_activity import background_deferred, operation_running

if TYPE_CHECKING:
    from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody
    from cadrumo.application.operations.composition import OperationComposedServices, OperationSubmission
    from cadrumo.application.operations.execution_actor import OperationExecutionCaller
    from cadrumo.application.operations.registry import (
        OperationPublicDefinitionContractV1,
        OperationPublicDefinitionDescriptionV1,
        OperationRegistry,
    )
    from cadrumo.application.user_profile.api_key_administration import ProfileDataKeyLoan
    from cadrumo.application.user_profile.automation_enrollment import AutomationInventory
    from cadrumo.application.user_profile.passphrase_rotation import ProfilePassphraseRotationOutcome
    from cadrumo.application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
    from cadrumo.application.workbench_generation_contracts import WorkbenchGenerationV1
    from cadrumo.application.workbench_generation_home_operation import (
        HomeGenerationState,
        WorkbenchHomeOperationRequest,
    )
    from cadrumo.application.workbench_generation_operation import WorkbenchGenerationOperationRequest
    from cadrumo.core.operations import OperationFrontendProjection
    from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
    from cadrumo.domain.calculations.registry.authority_artifact import ProfileDecodeContext
    from cadrumo.domain.deadlines.models import TaxpayerProfile
    from cadrumo_client.contracts.view_stream import ViewStreamSink, ViewStreamSinks
    from cadrumo_runtime.contracts.worker_authorization import WorkerAuthorityRequest

    from ..adapters.worker_authorization_client import WorkerAuthorizationClient
    from .automation_execution import WorkerAutomationAdministration
    from .operation_authority import ProfileWorkerOperationAuthority
    from .second_process import WorkerSecondProcess
    from .warm_heap import WarmHeapFreeze

_log = get_logger(__name__)
_PRIVATE_RESULT_RELEASE_ACTIONS = frozenset({AccessAction.RESULT, AccessAction.REVIEW})
_HELD_INVOCATIONS = 64
"""Operations whose invocation is held at once; a release of any other reads its record again."""
# How often a warm-up held back by a person's acts looks again whether they have fallen quiet.
_WARM_UP_POLL_SECONDS = 0.1


# What the first composition imports: its own entry points, the persistence and
# supervisor modules it binds, and the profile operations a session reads first.
_COMPOSITION_MODULES = (
    "cadrumo.entrypoints.operation_composition",
    "cadrumo.adapters.persistence.operations.durability_router",
    "cadrumo.adapters.persistence.operations.journal",
    "cadrumo.adapters.persistence.operations.lease",
    "cadrumo.adapters.persistence.operations.secure_references",
    "cadrumo.adapters.persistence.operations.typed_financial_operand_custody",
    "cadrumo.application.operations.composition",
    "cadrumo.application.user_profile.operations",
)


_RUNTIME_FIRST_READ_MODELS: tuple[DeferredModels, ...] = (
    DeferredModels(
        "cadrumo_client.contracts.access_vocabulary",
        (
            "OperationAccessRequest",
            "OperationAccessPolicy",
            "AccessScope",
            "DisclosurePermission",
        ),
    ),
    DeferredModels("cadrumo_client.contracts.projection_pages", ("ProjectionPage",)),
    DeferredModels(
        "cadrumo_runtime.contracts.profile_worker",
        (
            "ProfileWorkerOperationContract",
            "ProfileWorkerSubmission",
            "ProfileWorkerOperationReceipt",
            "ProfileWorkerObservation",
            "ProfileWorkerProjectionPage",
            "ProfileWorkerProjectionDocument",
        ),
    ),
    DeferredModels(
        "cadrumo_runtime.contracts.worker_authorization",
        (
            "WorkerAuthorizationRequest",
            "WorkerAuthorityCheck",
            "WorkerRetirementWatch",
            "WorkerRetirementBeat",
            "WorkerOperationsAdvanced",
            "WorkerAuthorizationAcknowledgement",
        ),
    ),
)
"""The runtime's and client's own contract models a person's first read builds, by defining module."""


def _family_import_failed(error: Exception) -> None:
    """Record an idle import that failed; the act that uses its module imports it again and reports the failure."""
    diagnostic_event(_log, "worker_operation_family_import_failed", fields=diagnostic_error_fields(error))


def _encoded_document(result: BaseModel) -> EncodedProjectionDocument:
    """Serialize one resolved projection to the canonical bytes a whole-result read delivers."""
    return encode_projection_document(projection_document(result, paged=True))


class ProfileWorkerOperationHost:
    """Own the existing services and publication lease, never a second dispatcher."""

    def __init__(
        self,
        custody: ProfileWorkerCustody,
        *,
        authorization: WorkerAuthorizationClient,
        view_streams: ViewStreamSinks | None = None,
        fixed_clock_instant: datetime | None = None,
        warm_heap: WarmHeapFreeze | None = None,
        after_composition: Callable[[], None] | None = None,
        second_process: WorkerSecondProcess | None = None,
    ) -> None:
        """Defer publication and backend loading until a governed capability needs it.

        ``view_streams`` opens the worker's view channel for a running Sede view;
        without it the view refuses every run. ``fixed_clock_instant`` is the
        fixed clock this worker admitted at its entry; its supervisor runs each
        registered operation's application work at that instant. ``warm_heap``
        is the process's freeze of its warm heap, held from each composition
        ahead of a person's first act until the session ends; without it
        nothing is frozen. ``after_composition`` runs once, on the composing
        thread, as soon as the composed services exist. ``second_process`` is
        the worker's second process for reads; without it every read runs here.
        """
        self.custody = custody
        self._warm_heap = warm_heap
        self._after_composition = after_composition
        self._second_process = second_process
        self._fixed_clock_instant = fixed_clock_instant
        self._view_streams = view_streams
        # A key added or displayed waits here for the person's own result request, and nowhere else.
        self._secret_replies = OperationSecretReplies()
        self._lifetime = ExitStack()
        self._authority: PinnedAuthorityOperation | None = None
        self.services: OperationComposedServices | None = None
        # What this worker's reads keep for one session; the composed services close it when a session ends.
        self._capture_memory: WorkbenchCaptureMemoryOwner | None = None
        self._client = authorization
        # Committed operations reach the runtime as a cue to their observers.
        self._record_effects: set[OperationId] = set()
        self._record_effects_guard = RLock()
        self._progress = OperationProgressReporter(self._report_progress)
        self.execution: ProfileWorkerOperationAuthority | None = None
        self.closed = False
        self._drain_result: OperationDrainResult | None = None
        self._output_tasks: dict[asyncio.Task[object], OperationId] = {}
        self._paged_delivery: PagedDelivery | None = None
        # What each recently released operation was asked to do, as its record pins it.
        self._invocations: OrderedDict[OperationId, OperationStoredInvocation] = OrderedDict()
        self.submissions: dict[OperationId, tuple[UUID, OperationSubmission]] = {}
        self.inventory_lock = asyncio.Lock()
        self.inventory_verified = False
        # Every operation that may still be unsettled: the journal's unsettled
        # records at first use, and each admission since.
        self.unsettled: set[OperationId] = set()
        # The unsettled operations whose records this build cannot vouch for; none is ever written from here.
        self.unknown_state: dict[OperationId, UnknownStateOperation] = {}
        self.lapse_lock = asyncio.Lock()
        self.lapse_checked_at: float | None = None
        # One composition and one authority lease, whichever thread asks first:
        # a worker thread serving an operation or the service loop.
        self._composition_lock = RLock()
        # The idle import of the composition graph. A sign-in never waits for
        # it; a composition does, so the two never import the graph at once.
        self._imports_lock = RLock()
        # Set once a person is admitted: from then on the person's reads, not idle imports, hold the interpreter.
        self._person_admitted = Event()
        # Held by the warm-up while it runs; a closing host waits for its step to end and wakes its wait.
        self._warming = Lock()
        self._closing = Event()
        # The composition a person's admission starts ahead of their first act.
        self._composition_ahead: asyncio.Task[None] | None = None
        self._profile_store_adoption: asyncio.Task[None] | None = None
        self._stored_answers_preparation: asyncio.Task[None] | None = None

    def _report_progress(self, operation_ids: tuple[OperationId, ...], settled: tuple[OperationId, ...]) -> None:
        with self._record_effects_guard:
            affected = self._record_effects.intersection(operation_ids)
        self._client.operations_advanced(operation_ids, records_changed=bool(affected), settled=settled)
        with self._record_effects_guard:
            self._record_effects.difference_update(affected)

    def _journal_committed(self, snapshot: OperationPersistedSnapshot) -> None:
        """Queue progress and a value-free invalidation after a settled record effect."""
        operation_running(
            snapshot.operation_id,
            running=snapshot.lifecycle not in {OperationLifecycle.TERMINAL, OperationLifecycle.WAITING_FOR_INTERACTION},
        )
        if snapshot.lifecycle is OperationLifecycle.TERMINAL and snapshot.effect is not OperationEffect.NONE:
            with self._record_effects_guard:
                self._record_effects.add(snapshot.operation_id)
        self._progress.committed(snapshot.operation_id, settled=snapshot.lifecycle is OperationLifecycle.TERMINAL)

    def _bind_execution(self, registry: OperationRegistry) -> ProfileWorkerOperationAuthority:
        from .operation_authority import ProfileWorkerOperationAuthority

        self.execution = ProfileWorkerOperationAuthority(
            custody=self.custody, client=self._client, registry=registry, authority_operation=self.pinned()
        )
        return self.execution

    def governed(self) -> AbstractContextManager[None]:
        """Scope governed facts to this worker's one pinned authority generation."""
        from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts

        return validating_governed_facts(self.pinned())

    def composed(self) -> OperationComposedServices:
        """Return the lazily composed services while the worker is open."""
        if self.closed:
            raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)
        services = self.services
        if services is not None:
            return services
        with self._imports_lock, self._composition_lock:
            if self.closed:
                raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)
            if self.services is None:
                started = monotonic()
                self.services = self._compose()
                _log.debug(
                    "worker operation composition total_seconds=%.3f (includes cold imports)", monotonic() - started
                )
                if self._after_composition is not None:
                    self._after_composition()
            return self.services

    def _await_composition(self) -> None:
        with self._composition_lock:
            return

    async def composed_off_loop(self) -> OperationComposedServices:
        """Join or start the one composition without holding the service loop.

        The first operation after a person's sign-in composes the registry; the
        loop keeps serving sign-ins and status on the other channel meanwhile.
        """
        if self.services is not None:
            return self.composed()
        return await asyncio.to_thread(self.composed)

    def _compose(self) -> OperationComposedServices:
        from cadrumo.application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
        from cadrumo.entrypoints.operation_composition import compose_operation_dependencies

        from ..application.door_switch import DoorSwitchStore

        # A form refresh after an export defers to the requests this worker serves; a stored-answers
        # refresh that stored something cues the profile's sessions to read again.
        capture_memory = WorkbenchCaptureMemoryOwner(
            deferred=background_deferred, refreshed=self._stored_answers_stored
        )
        self._capture_memory = capture_memory
        with startup_phase(_log, "worker_operation_compose"), self.governed():
            return compose_operation_dependencies(
                authority_operation=self.pinned(),
                operation_owner_id=self.custody.identity.operation_owner_id,
                execution_authority_factory=self._bind_execution,
                automation_inventory_reader=self._automation_inventory,
                automation_administration_factory=self._automation_administration,
                workbench_generation_reader=self._workbench_generation,
                workbench_home_reader=self._workbench_home,
                profile_rotation_finalizer=self._finalize_password_rotation,
                modelo_profile_resolver=self._modelo_profile,
                execution_caller_reader=self.execution_caller,
                sede_view_stream_opener=None if self._view_streams is None else self._open_sede_view,
                profile_data_key_lender=self._lend_profile_data_key,
                secret_reply_opener=self._open_secret_reply,
                door_switch_store=DoorSwitchStore,
                journal_committed=self._journal_committed,
                capture_memory=capture_memory,
                fixed_clock_instant=self._fixed_clock_instant,
                second_process_reads=self._second_process,
            )

    def warm_imports(self) -> None:
        """Import the composition's module graph while the worker waits for its first operation.

        A watched profile's worker starts before its password is typed and
        reaches readiness without this graph. Loading it now, key-free, keeps
        it off the first operation. A composition that starts meanwhile waits
        for these imports instead of racing them; a sign-in does not.

        The models the first reads build follow, with the modules that define
        them, then each registered operation's modules, so a person's first
        read does not import its operation family: that took seconds of the
        first read after sign-in. The entrypoint composition modules come last:
        an operation imports those from inside its functions, and the
        calendar's first read paid for the browser adapters one of them loads.
        A worker still idle after them loads the public registry facts a first
        calendar reads, then freezes the public heap so the admission's freeze
        does not walk it again.

        A person admitted before the modules and models are done would
        otherwise pay each one left inside the first act that needs it. From
        the admission on, the rest goes on one step at a time, and only once
        the store adoption every act waits for is done and the worker's
        requests and operations have been quiet a moment, so it never takes the
        interpreter from an act. The registry facts are then left to the
        calendar that reads them: deriving them is one long step that a read
        arriving meanwhile would wait behind.
        """
        with self._warming:
            self._warm_imports()

    def _warm_imports(self) -> None:
        # A worker already composed or admitted before its warm-up began has its first acts under way: it warms nothing.
        if not self._idle():
            return
        with self._imports_lock:
            if self.closed:
                return
            # A composition that already ran imported these itself.
            if self.services is None:
                with startup_phase(_log, "worker_operation_imports"):
                    for module in _COMPOSITION_MODULES:
                        import_module(module)
        # The first reads' models come before the rest of the families, as they import only what those reads use.
        if self._may_warm():
            self._prepare_first_read_models()
        with startup_phase(_log, "worker_operation_family_imports"):
            for module in (*OPERATION_FAMILY_MODULES, *ENTRYPOINT_COMPOSITION_MODULES):
                if not self._may_warm():
                    return
                try:
                    import_module(module)
                except Exception as error:
                    _family_import_failed(error)
                    return
        if self._idle():
            self._prepare_public_calendar_facts()
        if self._idle() and self._warm_heap is not None:
            with startup_phase(_log, "worker_public_heap_freeze"):
                self._warm_heap.freeze_public()

    def _prepare_public_calendar_facts(self) -> None:
        """Load the public registry facts a person's first calendar reads, while nobody is waiting for it."""
        from cadrumo.application.overview.calendar_public_facts import prepare_calendar_public_facts
        from cadrumo.core.time.clock import today_madrid
        from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

        with startup_phase(_log, "worker_public_calendar_facts"):
            try:
                with bundled_indexed_authority().operation() as operation:
                    prepare_calendar_public_facts(operation, today=today_madrid())
            except Exception as error:
                # The calendar that needs these facts derives them itself and reports any failure to its caller.
                diagnostic_event(_log, "worker_public_calendar_facts_failed", fields=diagnostic_error_fields(error))

    def _prepare_first_read_models(self) -> None:
        """Build the models a person's first reads build, while nobody is waiting for them."""
        from cadrumo.entrypoints.first_read_models import prepare_first_read_models

        with startup_phase(_log, "worker_first_read_models"):
            try:
                prepare_first_read_models(self._may_warm)
                if self._may_warm():
                    build_deferred_models(imported_models(_RUNTIME_FIRST_READ_MODELS))
            except Exception as error:
                # A model left deferred is built by the read that first needs it, as it always was.
                diagnostic_event(_log, "worker_first_read_models_failed", fields=diagnostic_error_fields(error))

    def _idle(self) -> bool:
        """Whether no person has been admitted or has acted since this worker started."""
        return not (self.closed or self.services is not None or self._person_admitted.is_set())

    def _may_warm(self) -> bool:
        """Wait while a person's acts hold the interpreter; answer whether the warm-up may take its next step.

        Before any admission it goes straight on. After one, it waits for the
        store adoption every act waits for and for the requests and operations
        to fall quiet; it stops once the host closes.
        """
        while not self.closed:
            if self._idle():
                return True
            adoption = self._profile_store_adoption
            if adoption is not None and adoption.done() and not background_deferred():
                return True
            if self._closing.wait(_WARM_UP_POLL_SECONDS):
                break
        return False

    def _await_warming(self) -> None:
        with self._warming:
            return

    def start_composition_ahead(self) -> None:
        """Compose the operation registry off the loop, once, as soon as a person is admitted.

        A person's first act otherwise composes the registry and brings the
        profile store to its layout itself; an act that arrives meanwhile joins
        the composition and the upgrade under way instead of starting them
        again, and a failed composition is left for that act to meet. Nothing
        registry-wide is walked here: the profile grounding index is built by the
        read that first needs it, so no background decode holds the interpreter
        against the person's reads.
        """
        self._person_admitted.set()
        running = self._composition_ahead
        # A later admission composes nothing again; it only freezes the warm heap its session reuses.
        if self.closed or (running is not None and (self._warm_heap is None or not running.done())):
            return
        self._composition_ahead = asyncio.create_task(
            self._prepare_ahead(None if self._warm_heap is None else self._warm_heap.epoch),
            name="profile-composition-ahead",
        )

    async def _prepare_ahead(self, freeze_epoch: int | None) -> None:
        await asyncio.to_thread(self._compose_ahead, freeze_epoch)
        services = self.services
        # The person's key is held from the admission on, which is all the upgrade needs.
        if services is not None and not self.closed:
            await self._adopt_profile_store(services)
            if self._second_process is not None:
                # Started only now: its registry must pin the generation this worker composed over.
                self._second_process.prepare()

    def _compose_ahead(self, freeze_epoch: int | None) -> None:
        """Compose for the person, then freeze the warm heap unless a session ended since ``freeze_epoch``."""
        if self.closed:
            return
        self._compose_for_person()
        # A host closing meanwhile joins this composition before it releases the freeze.
        if self._warm_heap is not None and freeze_epoch is not None and self.services is not None:
            self._warm_heap.freeze(freeze_epoch)

    async def _adopt_profile_store(self, services: OperationComposedServices) -> None:
        """Run the profile store's upgrade once, with the key held, before the first operation is admitted."""
        adoption = self._profile_store_adoption
        if adoption is None:
            adoption = self._profile_store_adoption = asyncio.create_task(
                self._run_profile_store_adoption(services), name="profile-store-adoption"
            )
        # A cancelled submitter must not cut the upgrade short for the operations behind it.
        await asyncio.shield(adoption)

    async def _run_profile_store_adoption(self, services: OperationComposedServices) -> None:
        """Upgrade the store off the loop; a failure is recorded and the worker keeps serving.

        The reads of a store left without its upgrade refuse it by themselves,
        and the next opening of the profile runs the upgrade again. Once the
        store is at its layout, the answers a Home read serves are brought up
        to date in the background, so the person's first Home finds them, and
        the profile's run index is brought up to the journal for its history.
        """
        try:
            await asyncio.to_thread(services.adopt_profile_store)
        except Exception as error:
            diagnostic_event(
                _log,
                "profile_store_adoption_failed",
                fields={**diagnostic_error_fields(error), "outcome": "failed"},
                level=logging.ERROR,
                primary_error=error,
            )
            return
        # The operations that waited for the upgrade do not wait for this as well.
        self._stored_answers_preparation = asyncio.create_task(
            asyncio.to_thread(self._prepare_after_adoption), name="stored-answers-preparation"
        )

    def _prepare_stored_answers(self) -> None:
        """Start the profile's stored-answers refresh in the person's language; a failure is left for the read."""
        from contextlib import nullcontext

        from cadrumo.adapters.persistence.storage.bucket.output_language_hint import read_bucket_output_language_hint
        from cadrumo.core.paths import effective_storage_root
        from cadrumo.entrypoints.workbench_generation_composition import compose_secure_stored_answers_refresh

        owner = self._capture_memory
        if owner is None or self.closed:
            return
        profile_id = str(self.custody.identity.binding.profile_id)
        try:
            # Readiness outcomes are kept per served language; the profile's hint is the language its Home is read in.
            language = read_bucket_output_language_hint(storage_root=effective_storage_root(), bucket_id=profile_id)
            language_scope = nullcontext() if language is None else override_settings(cadrumo_output_language=language)
            with language_scope, self.governed():
                compose_secure_stored_answers_refresh(
                    profile_id=profile_id, operation=self.pinned(), capture_memory=owner.for_profile(profile_id)
                )()
        except Exception as error:
            # The first Home read finds the answers not current, says they are being prepared and asks again.
            diagnostic_event(_log, "stored_answers_prepare_failed", fields=diagnostic_error_fields(error))

    def _index_operation_history(self) -> None:
        """Bring the profile's run index up to the journal; a failure leaves it to the first history read."""
        from cadrumo.entrypoints.operation_history_composition import index_profile_operation_history

        if self.closed:
            return
        try:
            with self.governed():
                index_profile_operation_history(str(self.custody.identity.binding.profile_id))
        except Exception as error:
            diagnostic_event(_log, "operation_history_index_failed", fields=diagnostic_error_fields(error))

    def _prepare_after_adoption(self) -> None:
        """Run, one after the other, what an opened profile's reads would otherwise wait for."""
        self._prepare_stored_answers()
        self._index_operation_history()

    def _stored_answers_stored(self) -> None:
        """Cue the profile's sessions to read again: a background refresh stored answers a read serves."""
        if self.closed:
            return
        try:
            self._client.operations_advanced((), records_changed=True)
        except Exception as error:
            # The next read finds the stored answers current by itself; only the prompt re-read is lost.
            diagnostic_event(_log, "stored_answers_cue_failed", fields=diagnostic_error_fields(error))

    def _compose_for_person(self) -> None:
        """Compose the registry ahead of the person's first act; a failure is left for that act to meet."""
        if self.services is not None:
            return
        try:
            self.composed()
        except Exception as error:
            diagnostic_event(_log, "worker_operation_compose_ahead_failed", fields=diagnostic_error_fields(error))

    async def _join_composition_ahead(self) -> None:
        """Wait for a composition ahead under way; a closed host starts none."""
        ahead = self._composition_ahead
        if ahead is not None:
            await await_cancellation_complete(asyncio.shield(ahead), task_name="profile-composition-ahead-join")

    def in_flight_operation_count(self) -> int:
        """Read the owning supervisor without creating services or touching custody."""
        services = self.services
        return 0 if services is None else services.submission.supervisor.in_flight_operation_count()

    def prepare(self) -> None:
        """Finish cold registry composition before the caller continues.

        Key-based admission keeps this one-time cost inside its own preparation
        budget. A person's sign-in never waits for it: composition starts once
        the sign-in is answered, off the service loop, and the first operation
        joins it.
        """
        with startup_phase(_log, "worker_operation_prepare"):
            self.composed()

    def execution_caller(self, identity: OperationIdentity) -> OperationExecutionCaller:
        """Answer from this worker's own admission binding, never from caller-supplied facts."""
        if self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        return self.execution.execution_caller(identity)

    def _open_sede_view(self, identity: OperationIdentity) -> ViewStreamSink:
        """Open the view stream bound to the desktop session that admitted this exact view."""
        streams = self._view_streams
        if streams is None or self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        session_id = self.execution.sede_view_session(identity)
        return streams.open_view(operation_id=identity.operation_id, session_id=session_id)

    @contextmanager
    def _lend_profile_data_key(self, identity: OperationIdentity, profile_id: UUID) -> Generator[ProfileDataKeyLoan]:
        """Lend this worker's binding and data key to a key act of the person's desktop session."""
        from cadrumo.adapters.persistence.storage.master_key.active_session import get_active_master_key
        from cadrumo.application.user_profile.api_key_administration import ProfileDataKeyLoan

        if self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        self.execution.desktop_person_session(identity)
        binding = self.custody.identity.binding
        if binding.profile_id != profile_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        yield ProfileDataKeyLoan(binding=binding, dek=get_active_master_key())

    def _open_secret_reply(self, identity: OperationIdentity) -> Callable[[bytearray], None]:
        """Bind a secret reply to the person's desktop session that admitted this exact act."""
        if self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        session_id = self.execution.desktop_person_session(identity)
        replies = self._secret_replies

        def deliver(payload: bytearray) -> None:
            replies.deposit(identity.operation_id, session_id, payload)

        return deliver

    def take_secret_reply(self, operation_id: OperationId, session_id: UUID) -> bytearray | None:
        """Hand over the secret reply an operation left for this session, once."""
        return self._secret_replies.take(operation_id, session_id)

    def _modelo_profile(self, operation: PinnedAuthorityOperation, /, as_of: date | None = None) -> TaxpayerProfile:
        """Read filing facts only from this worker's immutable profile custody."""
        from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
        from cadrumo.application.user_profile.projections import projection_for_taxpayer

        profile_id = str(self.custody.identity.binding.profile_id)
        repository = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=operation.profile_decode_context()
        )
        record = repository.load(profile_id)
        if str(record.profile_id) != profile_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return projection_for_taxpayer(
            record, schema=repository.session.profile_decode_context.schema, as_of=as_of, authority=operation
        )

    async def _finalize_password_rotation(
        self, identity: OperationIdentity, outcome: ProfilePassphraseRotationOutcome
    ) -> None:
        """Retire original custody after encrypted result persistence in COMMIT."""
        if self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        await self.execution.retire_password_successor(identity, outcome)

    async def _workbench_generation(
        self, identity: OperationIdentity, payload: WorkbenchGenerationOperationRequest
    ) -> WorkbenchGenerationV1:
        """Retain native read authority through one exact-profile generation capture."""
        from cadrumo.application.overview.home import HomeAccountSession, HomeSessionPosture
        from cadrumo.application.workflow.profile_bucket_scan import read_profile_bucket_by_id
        from cadrumo.entrypoints.workbench_generation_composition import compose_secure_workbench_generation_provider

        execution, services = self.execution, self.services
        if execution is None or services is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)

        def account_session() -> HomeAccountSession:
            execution.workbench_session(identity, payload)
            profile = read_profile_bucket_by_id(str(payload.profile_id), root=self.custody.root)
            if profile is None or profile.bucket_id != str(payload.profile_id):
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            lease = execution.workbench_session(identity, payload)
            return HomeAccountSession(
                posture=HomeSessionPosture.ACTIVE, profile_label=profile.label, expires_at=lease.expires_at
            )

        def capture() -> WorkbenchGenerationV1:
            with override_settings(cadrumo_output_language=payload.output_language.value), self.governed():
                provider = compose_secure_workbench_generation_provider(
                    profile_id=str(payload.profile_id),
                    operation=self.pinned(),
                    operation_contracts=services.public_contracts,
                    account_session_reader=account_session,
                )
                result = provider()
                account_session()
                return result

        async with execution.guard(identity, AccessAction.START):
            return await await_cancellation_complete(
                asyncio.to_thread(capture), task_name="runtime-workbench-generation"
            )

    async def _workbench_home(
        self, identity: OperationIdentity, payload: WorkbenchHomeOperationRequest
    ) -> HomeGenerationState:
        """Retain native read authority through one exact-profile Home capture, as for a generation."""
        from cadrumo.application.overview.home import HomeAccountSession, HomeSessionPosture
        from cadrumo.application.workflow.profile_bucket_scan import read_profile_bucket_by_id
        from cadrumo.entrypoints.workbench_generation_composition import compose_secure_workbench_home_reader

        execution = self.execution
        if execution is None or self.services is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)

        def account_session() -> HomeAccountSession:
            execution.workbench_session(identity, payload)
            profile = read_profile_bucket_by_id(str(payload.profile_id), root=self.custody.root)
            if profile is None or profile.bucket_id != str(payload.profile_id):
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            lease = execution.workbench_session(identity, payload)
            return HomeAccountSession(
                posture=HomeSessionPosture.ACTIVE, profile_label=profile.label, expires_at=lease.expires_at
            )

        capture_memory = self._capture_memory

        def capture() -> HomeGenerationState:
            with override_settings(cadrumo_output_language=payload.output_language.value), self.governed():
                reader = compose_secure_workbench_home_reader(
                    profile_id=str(payload.profile_id),
                    operation=self.pinned(),
                    account_session_reader=account_session,
                    capture_memory=None
                    if capture_memory is None
                    else capture_memory.for_profile(str(payload.profile_id)),
                )
                result = reader()
                account_session()
                return result

        async with execution.guard(identity, AccessAction.START):
            return await await_cancellation_complete(asyncio.to_thread(capture), task_name="runtime-workbench-home")

    def _automation_administration(
        self, identity: OperationIdentity, profile_id: UUID
    ) -> WorkerAutomationAdministration:
        if self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        from .automation_execution import WorkerAutomationAdministration

        return WorkerAutomationAdministration(self.execution, identity, profile_id)

    async def _automation_inventory(self, identity: OperationIdentity, profile_id: UUID) -> AutomationInventory:
        """Use the canonical operation identity, never caller-supplied authority facts."""
        if self.execution is None or self.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        return await self.execution.automation_inventory(identity, profile_id)

    def pinned(self) -> PinnedAuthorityOperation:
        """Return this worker’s pinned authority lease."""
        authority = self._authority
        if authority is not None:
            return authority
        from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

        with self._composition_lock:
            if self._authority is None:
                self._authority = self._lifetime.enter_context(bundled_indexed_authority().lease_operation())
            return self._authority

    def profile_decode_context(self) -> ProfileDecodeContext:
        """Use the same publication for password candidates and hosted operations."""
        return self.pinned().profile_decode_context()

    async def require_current_inventory(self) -> None:
        """Refuse unreadable startup state before any hosted private operation.

        Inventory only checks the current journal format and notes which records
        are unsettled. It replays no work. Each requested continuation still
        resolves encrypted provenance and goes through canonical lease
        reconciliation; only operations whose owner lapsed are then settled.
        """
        await self._verify_inventory()
        await self._settle_lapsed_operations()

    async def _verify_inventory(self) -> None:
        await verify_inventory(self)

    def _track_unsettled(self, operation_id: OperationId, definition_id: str) -> None:
        """Note an admission whose owner the lapse sweep may one day have to settle.

        An ephemeral operation is never noted: it ends with this worker, and
        once memory forgets it the durable journal the sweep would read never
        held it, so settling it would only take the journal lock and fail.
        """
        registry = self.composed().submission.supervisor.registry
        if registry.lookup_public_contract(definition_id).durability is not OperationDurability.EPHEMERAL:
            self.unsettled.add(operation_id)

    def release_delivered_result(self, operation_id: OperationId) -> None:
        """Drop what one delivery held for its continuation pages once its whole result has been written.

        The settled operation itself stays readable: a reader that lost or
        dropped the reply reads its result again by operation id. An ephemeral
        operation's record and result stay only within the ephemeral store's
        own settled lifetime and retention, and until the profile's last
        session ends.
        """
        delivery = self._paged_delivery
        if delivery is not None and delivery.operation_id == operation_id:
            self._paged_delivery = None
        self._invocations.pop(operation_id, None)
        services = self.services
        if services is not None:
            services.forget_delivered_snapshot(operation_id)
            # A result is read only from a terminal settlement, which has no review left to answer; the
            # bearer reserved at submission is dead weight unless an operation ended without being reviewed.
            services.discard_review_actor(operation_id)
        # The person has their answer: with nothing else running, what the heap gained is kept out of later passes.
        if self._warm_heap is not None and self.in_flight_operation_count() == 0:
            self._warm_heap.freeze_grown()

    def forget_settled_ephemeral(self) -> None:
        """Forget pending private projections: the worker outlives its last session, its reads do not."""
        self._paged_delivery = None
        self._invocations.clear()
        services = self.services
        if services is not None:
            services.forget_settled_ephemeral()

    def end_session_reads(self) -> None:
        """Drop what reads kept for reuse: a session that locked, signed out or lapsed ends that reuse.

        The composed services also drop it when they drain, so a closed host keeps none.
        """
        if self._warm_heap is not None:
            self._warm_heap.release()
        services = self.services
        if services is not None:
            services.end_session_reads()

    async def _settle_lapsed_operations(self) -> None:
        await settle_lapsed_operations(self)

    def contract(self, session_id: UUID, definition_id: str) -> OperationPublicDefinitionContractV1:
        """Resolve an allowed definition from the real production service inventory."""
        # The access policy reads the operation registry, which a ready worker has not imported yet.
        from cadrumo.application.operations.person_acts import eligible_for_outside_agent, operation_policy_table
        from cadrumo.application.user_profile.access_policy import scope_admits_operation

        lease = self.custody.require(session_id)
        registry = self.composed().observation.registry
        # The declared act answers the row without composing the operation, as a description needs no handler.
        row = operation_policy_table(registry).get(definition_id)
        eligible = row is not None and eligible_for_outside_agent(row)
        if not scope_admits_operation(lease.scope, definition_id, eligible=eligible):
            raise AutomationCustodyError(AutomationCustodyCode.CREDENTIAL_REJECTED)
        for definition in self.composed().public_contracts.definitions:
            if definition.definition_id == definition_id:
                self.custody.require(session_id)
                return definition
        raise AutomationCustodyError(AutomationCustodyCode.UNAVAILABLE)

    def describe(self, session_id: UUID, definition_id: str) -> OperationPublicDefinitionDescriptionV1:
        """Bind discovery to the same live custody and exact registered request model."""
        self.contract(session_id, definition_id)
        description = self.composed().observation.registry.describe_public_definition(definition_id)
        self.custody.require(session_id)
        return description

    async def submit(
        self, *, session_id: UUID, frontend: OperationFrontendProjection, request: OperationRequest[BaseModel]
    ) -> OperationSubmission:
        """Admit a fresh invocation through the canonical supervisor and live authority."""
        await self.custody.require_off_loop(session_id)
        await self.require_current_inventory()
        refuse_unknown_state_conflict(self, request.definition_id, request.subject_ref)
        services = self.composed()
        await self._adopt_profile_store(services)
        execution = self.execution
        if execution is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        from .worker_operation_binding import WorkerOperationBinding

        operation_id = new_operation_id()
        await execution.bind(operation_id, WorkerOperationBinding(session_id, frontend, request))

        async def admit() -> OperationSubmission:
            # Guard and canonical admission execute in the same retained task.
            # Cancelling the caller cannot release custody while a repository
            # thread still writes, or discard a binding after durable admission.
            try:
                identity = OperationIdentity(
                    operation_id=operation_id, definition_id=request.definition_id, subject_ref=request.subject_ref
                )
                async with execution.guard(identity, AccessAction.SUBMIT):
                    submitted = await services.submission.submit(
                        request,
                        actor_ref=f"session:{session_id}",
                        operation_id=operation_id,
                        provenance=await execution.capture_provenance(identity),
                    )
                    if submitted.receipt.operation_id == operation_id:
                        self.submissions[operation_id] = session_id, submitted
                        self._track_unsettled(operation_id, request.definition_id)
                    else:
                        # Replay does not revive the original response bearer.
                        execution.discard(operation_id)
                    return submitted
            except OperationSubjectBusyError as busy:
                execution.discard(operation_id)
                # The log and the refused frontend both name the holder: it is the operation to follow.
                _log.warning(
                    "operation subject busy definition=%s holder=%s",
                    request.definition_id,
                    busy.holder_operation_id or "unknown",
                )
                raise ProfileAccessRefusedError(
                    AccessDenialCode.SUBJECT_BUSY,
                    holder_operation_id=busy.holder_operation_id,
                    holder_started_at=busy.holder_started_at,
                    holder_releases_by=busy.holder_releases_by,
                ) from None
            except OperationIdempotencyKeySpentError as spent:
                execution.discard(operation_id)
                raise AutomationCustodyError(
                    AutomationCustodyCode.INVALID, request_faults=(registered_error_fault(spent),)
                ) from None
            except RepositoryError:
                execution.discard(operation_id)
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None
            except BaseException:
                execution.discard(operation_id)
                raise

        return await await_cancellation_complete(admit(), task_name="profile-operation-admission")

    async def start(self, operation_id: OperationId, session_id: UUID) -> OperationId:
        """Start only an invocation already bound by this worker's admission door."""
        await self._require_owner(operation_id, session_id)
        await self.require_current_inventory()
        refuse_unknown_state_operation(self, operation_id)
        try:
            with self.governed():
                return await self.composed().submission.start(operation_id)
        except AutomationCustodyError as unheard:
            # A runtime that cannot be heard admits no START. The admission would otherwise stay
            # unstarted, holding its subject's lease against every later submission.
            await self._settle_undelivered_admission(operation_id, session_id, unheard)
            raise
        except (RepositoryError, ValueError):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None

    async def settlement(self, identity: OperationIdentity, *, timeout: float) -> bool:
        """Wait for the admitted rotation's terminal journal."""
        return await settlement(self, identity, timeout=timeout)

    @asynccontextmanager
    async def operation_secret(
        self,
        session_id: UUID,
        requirement: OperationSecretRequirement,
        *,
        frontend: OperationFrontendProjection,
        secret: bytearray | None = None,
    ) -> AsyncGenerator[WorkerAuthorityRequest]:
        """Authorize only the original submitter's exact one-use secret requirement."""
        try:
            operation_id = requirement.identity.operation_id
            await self._require_owner(operation_id, session_id)
            original = self.submissions.get(operation_id)
            if (
                original is None
                or original[0] != session_id
                or original[1].receipt.secret_requirement != requirement
                or now() >= requirement.expires_at
            ):
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            async with self.release(session_id, operation_id, frontend, AccessAction.SUBMIT) as authorization:
                try:
                    if secret is None:
                        await self.composed().submission.require_secret_ready(requirement)
                    else:
                        await await_cancellation_complete(
                            self.composed().submission.submit_secret(requirement, secret),
                            task_name="profile-operation-secret",
                        )
                except (RepositoryError, ValueError):
                    raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None
                yield authorization
        finally:
            if secret is not None:
                zeroize_secret_buffer(secret)

    async def resume(
        self, operation_id: OperationId, session_id: UUID, *, frontend: OperationFrontendProjection
    ) -> OperationId:
        """Reauthorize stored intent and let its existing owner reconcile before entry."""
        await self.custody.require_off_loop(session_id)
        await self.require_current_inventory()
        refuse_unknown_state_operation(self, operation_id)
        services = self.composed()
        invocation = await self.stored_invocation(operation_id, require_idle=True)
        execution = self.execution
        if execution is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        from .worker_operation_binding import WorkerOperationBinding

        binding = WorkerOperationBinding(session_id, frontend, invocation.request, invocation.provenance)
        async with execution.guard_binding(invocation.identity, AccessAction.RESUME, binding):
            await execution.bind_reentry(operation_id, binding)
        try:
            # START/RESUME at actual entry and COMMIT each acquire fresh guards.
            with self.governed():
                return await services.submission.continue_operation(operation_id)
        except (RepositoryError, ValueError):
            execution.discard(operation_id)
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None

    @asynccontextmanager
    async def observe(
        self, session_id: UUID, request: OperationObservationRequestV1, *, frontend: OperationFrontendProjection
    ) -> AsyncGenerator[tuple[OperationObservationResultV1, WorkerAuthorityRequest]]:
        """Lend a canonical projection only while its native disclosure guard is held."""
        async with self.release(
            session_id, request.operation_id, frontend, AccessAction.OBSERVE, authorized_on_output=True
        ) as authorization:
            observed = await await_cancellation_complete(
                self.composed().observation.observe(request), task_name="profile-operation-observation"
            )
            yield observed, authorization

    @asynccontextmanager
    async def release(
        self,
        session_id: UUID,
        operation_id: OperationId,
        frontend: OperationFrontendProjection,
        action: AccessAction,
        *,
        authorized_on_output: bool = False,
    ) -> AsyncGenerator[WorkerAuthorityRequest]:
        """Bind each internal projection to policy the runtime must recheck on final output.

        ``authorized_on_output`` names a body that changes nothing and whose
        reply only the runtime sends on: that recheck is then the one
        authorization, taken as the reply is written.
        """
        async with self._release_invocation(
            session_id, operation_id, frontend, action, authorized_on_output=authorized_on_output
        ) as (authorization, _invocation):
            yield authorization

    @asynccontextmanager
    async def _release_invocation(
        self,
        session_id: UUID,
        operation_id: OperationId,
        frontend: OperationFrontendProjection,
        action: AccessAction,
        *,
        retained: OperationStoredInvocation | None = None,
        authorized_on_output: bool = False,
    ) -> AsyncGenerator[tuple[WorkerAuthorityRequest, OperationStoredInvocation]]:
        """Hold the release guard over ``retained``, or over the invocation read afresh."""
        await self.custody.require_off_loop(session_id)
        await self.require_current_inventory()
        refuse_unknown_state_operation(self, operation_id)
        self.composed()
        execution = self.execution
        if execution is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        task = asyncio.current_task()
        if task is None or task in self._output_tasks:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        self._output_tasks[task] = operation_id
        from cadrumo.application.workbench_generation_identity import (
            WORKBENCH_GENERATION_OPERATION_DEFINITION_ID,
            WORKBENCH_HOME_OPERATION_DEFINITION_ID,
        )

        from .worker_operation_binding import WorkerOperationBinding

        try:
            invocation = retained if retained is not None else await self._pinned_invocation(operation_id)
            binding = WorkerOperationBinding(session_id, frontend, invocation.request, invocation.provenance)
            # The full-owner workbench projection and Home are released only
            # to the session that generated them; observing their lifecycle
            # discloses operation metadata alone and stays caller-independent.
            owner_only = action in _PRIVATE_RESULT_RELEASE_ACTIONS and invocation.identity.definition_id in {
                WORKBENCH_GENERATION_OPERATION_DEFINITION_ID,
                WORKBENCH_HOME_OPERATION_DEFINITION_ID,
            }
            # An owner-only release is authorized here and not where its reply
            # is sent: a caller with no authority to read is refused as that,
            # before the ownership check can say it is not the owner.
            async with execution.guard_binding(
                invocation.identity, action, binding, authorized_on_output=authorized_on_output and not owner_only
            ) as authorization:
                if owner_only:
                    await execution.require_owner(operation_id, session_id)
                yield authorization, invocation
        finally:
            self._output_tasks.pop(task, None)

    @asynccontextmanager
    async def release_submission(
        self, session_id: UUID, operation_id: OperationId, frontend: OperationFrontendProjection
    ) -> AsyncGenerator[WorkerAuthorityRequest]:
        """Release a fresh admission's receipt, settling the admission when its submitter is refused it.

        The admission is durable before its receipt is released. Withheld, the
        receipt leaves nobody able to start the operation, and an unstarted
        operation keeps its subject's lease and refuses every later submission
        for that subject.
        """
        released = False
        try:
            async with self.release(
                session_id, operation_id, frontend, AccessAction.SUBMIT, authorized_on_output=True
            ) as authorization:
                released = True
                yield authorization
        except (ProfileAccessRefusedError, AutomationCustodyError) as refusal:
            if not released:
                await self._settle_undelivered_admission(operation_id, session_id, refusal)
            raise

    async def abandon_submission(self, operation_id: OperationId, session_id: UUID) -> bool:
        """Settle a parent's withheld receipt without reviving its former authority.

        Cleanup is restricted to this session's original admission before any
        executor entry. Running or settled operations keep their own course.
        """
        original = self.submissions.get(operation_id)
        if original is None or original[0] != session_id:
            return False
        snapshot = await self.composed().submission.supervisor.inspect(operation_id)
        if snapshot.lifecycle is not OperationLifecycle.CREATED or snapshot.executor_entered_at is not None:
            return False
        await self._settle_undelivered_admission(
            operation_id, session_id, ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        )
        return operation_id not in self.submissions

    async def _settle_undelivered_admission(
        self, operation_id: OperationId, session_id: UUID, refusal: ProfileAccessRefusedError | AutomationCustodyError
    ) -> None:
        original = self.submissions.get(operation_id)
        if original is None or original[0] != session_id:
            # A replayed receipt names an earlier admission, which keeps its own course.
            return
        reason = (
            refusal
            if isinstance(refusal, ProfileAccessRefusedError)
            else ProfileAccessRefusedError(AccessDenialCode.AUTHENTICATION_REQUIRED)
        )
        try:
            services = self.composed()
            await services.submission.supervisor.settle_refused_start(operation_id, reason)
        except (RepositoryError, ValueError):
            _log.warning("undelivered admission left unsettled operation=%s", operation_id)
            return
        services.discard_review_actor(operation_id)
        if original[1].response_capability is not None:
            original[1].response_capability.close()
        self.submissions.pop(operation_id, None)
        self._invocations.pop(operation_id, None)
        if self.execution is not None:
            self.execution.discard(operation_id)

    async def _pinned_invocation(self, operation_id: OperationId) -> OperationStoredInvocation:
        """Return what ``operation_id`` was asked to do, read from its record once for its releases.

        An operation's record pins its identity, request and admission provenance
        by digest when it is admitted, and no advance changes them, so every
        release of one operation resolves the same three. Each release still
        takes its own authority guard over them; only the repeated read of the
        record and its two encrypted operands is spared.
        """
        held = self._invocations.get(operation_id)
        if held is not None:
            self._invocations.move_to_end(operation_id)
            return held
        invocation = await self.stored_invocation(operation_id)
        self._invocations[operation_id] = invocation
        while len(self._invocations) > _HELD_INVOCATIONS:
            self._invocations.popitem(last=False)
        return invocation

    async def stored_invocation(
        self, operation_id: OperationId, *, require_idle: bool = False
    ) -> OperationStoredInvocation:
        """Read an invocation through the governed operation store."""
        try:
            with self.governed():
                return await self.composed().submission.stored_invocation(operation_id, require_idle=require_idle)
        except (RepositoryError, KeyError, ValueError):
            # Unknown, damaged, foreign-profile and stale-contract records have
            # the same safe refusal. Their contents never become a projection.
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None

    @asynccontextmanager
    async def project(
        self,
        session_id: UUID,
        request: OperationResultProjectionRequestV1 | OperationReviewProjectionRequestV1,
        *,
        frontend: OperationFrontendProjection,
    ) -> AsyncGenerator[tuple[dict[str, JsonValue], WorkerAuthorityRequest]]:
        """Serialize only the canonical registered public projection under consent."""
        operation_id, action = projection_target(request)
        async with self.release(session_id, operation_id, frontend, action, authorized_on_output=True) as authorization:
            result = await self._resolve_projection(request, session_id, frontend, page=None)
            yield projection_document(result, paged=False), authorization

    @asynccontextmanager
    async def project_page(
        self,
        session_id: UUID,
        request: OperationResultProjectionRequestV1 | OperationReviewProjectionRequestV1,
        *,
        frontend: OperationFrontendProjection,
        page: ProjectionPageRequest,
    ) -> AsyncGenerator[tuple[ProjectionPage, WorkerAuthorityRequest]]:
        """Release one page, reusing only what the same delivery already resolved.

        Every page takes the disclosure guard and rechecks the settled result; a
        later page spares the invocation read and the whole-document encoding.
        """
        operation_id, action = projection_target(request)
        held = self._paged_delivery
        continued = (
            held
            if page.offset > 0
            and held is not None
            and held.operation_id == operation_id
            and held.session_id == session_id
            and held.frontend is frontend
            else None
        )
        async with self._release_invocation(
            session_id,
            operation_id,
            frontend,
            action,
            retained=None if continued is None else continued.invocation,
            authorized_on_output=True,
        ) as (authorization, invocation):
            result = await self._resolve_projection(request, session_id, frontend, page=page)
            if continued is not None and continued.result is result:
                document = continued.document
            else:
                document = encode_projection_document(projection_document(result, paged=True))
                self._paged_delivery = PagedDelivery(operation_id, session_id, frontend, invocation, result, document)
            yield project_encoded_page(document, page), authorization

    @asynccontextmanager
    async def project_document(
        self,
        session_id: UUID,
        request: OperationResultProjectionRequestV1,
        *,
        frontend: OperationFrontendProjection,
    ) -> AsyncGenerator[tuple[EncodedProjectionDocument, WorkerAuthorityRequest]]:
        """Release a settled result whole: the document its pages are sliced from, under one disclosure guard."""
        async with self.release(
            session_id, request.operation_id, frontend, AccessAction.RESULT, authorized_on_output=True
        ) as authorization:
            result = await self._resolve_projection(request, session_id, frontend, page=None)
            # Encoding a large result takes long enough to hold every other request of the profile.
            document = await asyncio.to_thread(_encoded_document, result)
            if len(document.encoded) > PROJECTION_DOCUMENT_MAX_BYTES:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
            yield document, authorization

    async def _resolve_projection(
        self,
        request: OperationResultProjectionRequestV1 | OperationReviewProjectionRequestV1,
        session_id: UUID,
        frontend: OperationFrontendProjection,
        *,
        page: ProjectionPageRequest | None,
    ) -> BaseModel:
        """Resolve the registered public model; a polymorphic one keeps its validated fields when dumped."""
        services = self.composed()
        if isinstance(request, OperationResultProjectionRequestV1):
            return await await_cancellation_complete(
                services.result.resolve(
                    request,
                    BaseModel,
                    snapshot_scope=(session_id, frontend) if page is not None else None,
                    continue_snapshot=page is not None and page.offset > 0,
                ),
                task_name="profile-operation-result",
            )
        return await await_cancellation_complete(
            services.review.resolve(request, BaseModel), task_name="profile-operation-review"
        )

    async def _require_owner(self, operation_id: OperationId, session_id: UUID) -> None:
        if self.execution is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        await self.execution.require_owner(operation_id, session_id)

    @asynccontextmanager
    async def manage(
        self,
        session_id: UUID,
        request: OperationManagementRequest,
        *,
        frontend: OperationFrontendProjection,
    ) -> AsyncGenerator[tuple[dict[str, JsonValue], WorkerAuthorityRequest]]:
        """Manage an operation under its response and release authority."""
        async with manage_operation(self, session_id, request, frontend=frontend) as result:
            yield result

    async def submit_financial_input(
        self,
        *,
        session_id: UUID,
        frontend: OperationFrontendProjection,
        definition_id: str,
        subject_ref: str,
        input_json: str,
    ) -> OperationSubmission:
        """Admit transient financial input through its registered contract."""
        return await submit_financial_input(
            self,
            session_id=session_id,
            frontend=frontend,
            definition_id=definition_id,
            subject_ref=subject_ref,
            input_json=input_json,
        )

    async def submit_payload(
        self,
        *,
        session_id: UUID,
        frontend: OperationFrontendProjection,
        definition_id: str,
        subject_ref: str,
        payload_json: str,
        idempotency_key: str | None = None,
        omit_failure_detail: bool = False,
    ) -> OperationSubmission:
        """Admit a decoded registered operation payload."""
        return await submit_payload(
            self,
            session_id=session_id,
            frontend=frontend,
            definition_id=definition_id,
            subject_ref=subject_ref,
            payload_json=payload_json,
            idempotency_key=idempotency_key,
            omit_failure_detail=omit_failure_detail,
        )

    async def close(self) -> OperationDrainResult:
        """Bound canonical drain; retain publication while native containment is required."""
        if self._drain_result is not None:
            return self._drain_result
        self.closed = True
        self._closing.set()
        self._invocations.clear()
        if self._second_process is not None:
            await await_cancellation_complete(
                asyncio.to_thread(self._second_process.close), task_name="profile-second-process-close"
            )
        # A composition an operation already started finishes, off the loop, and
        # is drained like any other; none can start once the host is closed.
        await await_cancellation_complete(
            asyncio.to_thread(self._await_composition), task_name="profile-operation-compose-join"
        )
        # The composition reads through the lifetime lease, so it ends before that lease can close.
        await self._join_composition_ahead()
        # So does a warm-up step under way; it takes no further step once the host is closed.
        await await_cancellation_complete(asyncio.to_thread(self._await_warming), task_name="profile-warm-up-join")
        if self._warm_heap is not None:
            self._warm_heap.release()
        result = (
            await await_cancellation_complete(
                self.services.drain(timedelta(seconds=5)), task_name="profile-operation-drain"
            )
            if self.services is not None
            else OperationDrainResult(unresolved=(), recovery_required=())
        )
        if self._output_tasks:
            # Canonical execution drain does not own frontend projection tasks.
            # Retain their publication until the parent contains this worker.
            result = OperationDrainResult(
                unresolved=tuple(sorted(set(result.unresolved) | set(self._output_tasks.values()))),
                recovery_required=result.recovery_required,
            )
        self._drain_result = result
        self._secret_replies.close()
        # The drain's settlements are reported before the host lets go.
        await await_cancellation_complete(
            asyncio.to_thread(self._progress.close), task_name="profile-operation-progress-close"
        )
        if not result.needs_containment:
            self._lifetime.close()
            if self._authority is not None:
                from cadrumo.domain.calculations.registry.authority import release_bundled_indexed_authority

                # The worker admitted the process-shared owner for this lease; close its
                # database handles with the host rather than at interpreter teardown.
                release_bundled_indexed_authority()
        return result
