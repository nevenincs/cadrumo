"""The second process of a profile worker: it runs the worker's pure reads and nothing else.

Its worker starts it with its own command line, lends it the profile key for
each read and tells it when to give the key back. It composes the same
registry over the same pinned authority, but its supervisor admits nothing:
it has no runtime channel, no journal of its own acts and no session. It
answers a read only by running that read's registered executor against a
context that can publish phases, store one result and declare no effect.
Whatever else an executor asks of the context, anything it asks of what only
the worker keeps, a result that is not the stored one, or any failure, is a
decline, and the worker then runs the read itself. It migrates no stored
record and starts no work that outlives a read; what its reads keep for
reuse is dropped when the key is given back.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, ExitStack
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import BinaryIO, override
from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from cadrumo.adapters.persistence.storage.master_key.lent_key_session import (
    KeySessionLoan,
    adopt_key_session_loan,
    return_key_session_loan,
)
from cadrumo.adapters.persistence.storage.master_key.profile_worker_binding import profile_worker_binding
from cadrumo.application.modelo.edit_refusal_projection import (
    ModeloEditCalculationPrerequisiteV1,
    ModeloEditRefusalProjectionStore,
)
from cadrumo.application.operations.events import OperationEventCode, OperationLogSeverity
from cadrumo.application.operations.execution_actor import OperationExecutionCaller
from cadrumo.application.operations.models import (
    OperationDiagnosticReference,
    OperationIdentity,
    OperationRequest,
    OperationRevision,
)
from cadrumo.application.operations.operation_family_modules import (
    ENTRYPOINT_COMPOSITION_MODULES,
    OPERATION_FAMILY_MODULES,
)
from cadrumo.application.operations.owner import (
    OperationCancellationScope,
    OperationCleanupOwner,
    OperationDeadlineAccess,
    OperationEventEmitter,
    OperationInteractionAccess,
    OperationSecureOperandLookup,
)
from cadrumo.application.operations.persistence.journal import serialize_operation_operand
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.second_process_read import reads_elsewhere
from cadrumo.application.operations.secret_submission import OperationEphemeralSecretAccess
from cadrumo.application.operations.supervisor_execution import fixed_clock_application_work
from cadrumo.application.operations.typed_financial_operand_context import BoundTypedFinancialOperandAccess
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.language_resolver import adopt_profile_output_language
from cadrumo.application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.logging import configure_logging, get_logger
from cadrumo.core.operations import OperationEffect
from cadrumo.core.operator_progress import OperatorDisplayCode
from cadrumo.core.reading_process import declare_reading_process
from cadrumo.core.storage_environment import withheld_child_settings
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

from .second_process_frames import SecondProcessClosedError, read_frame, read_message, text, write_frame, write_message
from .warm_heap import WarmHeapFreeze

_LOGGER = get_logger(__name__)


_CALLER = TypeAdapter(OperationExecutionCaller)


class _DeclinedError(Exception):
    """The executor asked for something only its worker has."""


class _Declined:
    """Whether the read under way asked for something this process never has.

    Remembered where it is asked rather than where it is caught: an executor
    may turn the failure into a result of its own, and the worker should still
    stop sending that operation here.
    """

    def __init__(self) -> None:
        self.for_good = False

    def lasting(self) -> _DeclinedError:
        self.for_good = True
        return _DeclinedError()


class _NoEditPrerequisites(ModeloEditRefusalProjectionStore):
    """A refused Apply names its prerequisite in the worker that ran it; none is ever kept here."""

    def __init__(self, declined: _Declined) -> None:
        super().__init__()
        self._declined = declined

    @override
    def retain(self, prerequisite: ModeloEditCalculationPrerequisiteV1) -> None:
        raise self._declined.lasting()

    @override
    def take(
        self, operation_id: str, *, work_unit_id: str, baseline_id: str, calculation_revision_id: str | None
    ) -> ModeloEditCalculationPrerequisiteV1 | None:
        raise self._declined.lasting()


class _NoAuthority:
    """This process admits no operation: its registry is read, never run through a supervisor."""

    async def require[Payload: BaseModel](
        self, *, identity: OperationIdentity, request: OperationRequest[Payload], action: AccessAction
    ) -> None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)

    def commit_guard(self, identity: OperationIdentity) -> AbstractAsyncContextManager[None]:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


class _Events:
    """Keep a read's phases and its effect for the worker to publish; a read publishes nothing else."""

    def __init__(self, declined: _Declined) -> None:
        self._declined = declined
        self.phases: list[str] = []
        self.effects: list[OperationEffect] = []

    async def phase(self, phase_code: OperationEventCode) -> None:
        self.phases.append(phase_code)

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)

    async def progress(
        self,
        *,
        completed: int,
        total: int,
        unit_code: OperationEventCode | None = None,
        subject_code: OperationEventCode | None = None,
    ) -> None:
        raise self._declined.lasting()

    async def log(
        self,
        *,
        code: OperationEventCode,
        severity: OperationLogSeverity,
        diagnostic_ref: OperationDiagnosticReference | None = None,
    ) -> None:
        raise self._declined.lasting()

    async def notice(
        self,
        notice_code: OperationEventCode,
        *,
        display_code: OperatorDisplayCode | None = None,
        expires_at: datetime | None = None,
    ) -> None:
        raise self._declined.lasting()

    async def diagnostic(self, diagnostic_ref: OperationDiagnosticReference) -> None:
        raise self._declined.lasting()


class _Operands:
    """Keep the one result a read stores, serialized as the worker's own store would hold it."""

    def __init__(self, declined: _Declined) -> None:
        self._declined = declined
        self.stored: list[bytes] = []
        self.references: list[ContentDigest] = []

    async def put(self, operand: BaseModel, *, written_at: datetime) -> ContentDigest:
        payload = serialize_operation_operand(operand)
        self.stored.append(payload)
        self.references.append(sha256_hex(payload))
        return self.references[-1]

    async def resolve[OperandT: BaseModel](self, reference: ContentDigest, operand_type: type[OperandT]) -> OperandT:
        raise self._declined.lasting()


class _ReadContext:
    """What a pure read may use of an executor context; reaching for anything else declines the read."""

    def __init__(
        self, identity: OperationIdentity, authority_operation: PinnedAuthorityOperation, declined: _Declined
    ) -> None:
        self._identity = identity
        self._authority_operation = authority_operation
        self._declined = declined
        self.read_events = _Events(declined)
        self.read_operands = _Operands(declined)

    @property
    def identity(self) -> OperationIdentity:
        return self._identity

    @property
    def authority_operation(self) -> PinnedAuthorityOperation:
        return self._authority_operation

    @property
    def events(self) -> OperationEventEmitter:
        return self.read_events

    @property
    def operands(self) -> OperationSecureOperandLookup:
        return self.read_operands

    @property
    def effect(self) -> OperationEffect:
        return OperationEffect.NONE

    @property
    def revision(self) -> OperationRevision:
        raise self._declined.lasting()

    @property
    def cancellation(self) -> OperationCancellationScope:
        raise self._declined.lasting()

    @property
    def deadlines(self) -> OperationDeadlineAccess:
        raise self._declined.lasting()

    @property
    def ephemeral_secret(self) -> OperationEphemeralSecretAccess:
        raise self._declined.lasting()

    @property
    def typed_financial_operand(self) -> BoundTypedFinancialOperandAccess:
        raise self._declined.lasting()

    @property
    def cleanup(self) -> OperationCleanupOwner:
        raise self._declined.lasting()

    @property
    def interactions(self) -> OperationInteractionAccess:
        raise self._declined.lasting()


def take_worker_pipes() -> tuple[BinaryIO, BinaryIO]:
    """Take the worker's two pipes off the standard streams, before anything else can write to them.

    The answers travel on what was standard output; from here on standard
    output is standard error, so no log line or stray print can enter an answer.
    """
    sys.stdout.flush()
    requests = os.fdopen(os.dup(0), "rb")
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    return requests, answers


def _prepare_for_reads() -> None:
    """Import the operation families and build the models first reads build, before saying it is ready.

    A read sent here otherwise pays them inside itself. Until this process is
    ready the worker, already warm, serves the reads itself. A failure is left
    to the read that needs the module or model, as in the worker.
    """
    from cadrumo.entrypoints.first_read_models import prepare_first_read_models

    try:
        for module in (*OPERATION_FAMILY_MODULES, *ENTRYPOINT_COMPOSITION_MODULES):
            import_module(module)
        prepare_first_read_models()
    except Exception as error:
        _LOGGER.debug("second process left its read preparation error_type=%s", type(error).__name__)


def serve_second_process(
    pipes: tuple[BinaryIO, BinaryIO],
    *,
    storage_root: Path,
    worker_id: UUID,
    fixed_clock_instant: datetime | None,
    composition: Callable[[], AbstractContextManager[None]],
) -> int:
    """Answer the worker's reads until it closes the pipe."""
    requests, answers = pipes
    try:
        identity = ProfileWorkerIdentity.model_validate_json(text(read_message(requests), "identity"))
    except (SecondProcessClosedError, ValueError):
        return 2
    if identity.worker_id != worker_id:
        return 2
    profile_worker_binding.bind(identity, storage_root=storage_root)
    declare_reading_process()
    bucket_id = str(identity.binding.profile_id)
    registries: list[OperationRegistry] = []
    declined = _Declined()
    memory = WorkbenchCaptureMemoryOwner(refreshes=False)
    heap = WarmHeapFreeze()

    callers: dict[OperationIdentity, OperationExecutionCaller] = {}

    def lent_caller(identity: OperationIdentity) -> OperationExecutionCaller:
        # Who a read was admitted for is the worker's to say; it says so with each read, or the read is its own.
        caller = callers.get(identity)
        if caller is None:
            raise _DeclinedError
        return caller

    def keep_registry(registry: OperationRegistry) -> _NoAuthority:
        registries.append(registry)
        return _NoAuthority()

    with ExitStack() as scope:
        scope.enter_context(override_settings(cadrumo_storage_root=storage_root, cadrumo_active_profile=bucket_id))
        scope.enter_context(withheld_child_settings())
        configure_logging()
        scope.enter_context(composition())
        scope.callback(return_key_session_loan)
        authority = scope.enter_context(bundled_indexed_authority().lease_operation())
        from cadrumo.entrypoints.operation_composition import compose_operation_dependencies

        with validating_governed_facts(authority):
            compose_operation_dependencies(
                authority_operation=authority,
                operation_owner_id=identity.operation_owner_id,
                execution_authority_factory=keep_registry,
                execution_caller_reader=lent_caller,
                capture_memory=memory,
                edit_prerequisite_store=_NoEditPrerequisites(declined),
                fixed_clock_instant=fixed_clock_instant,
            )
        registry = registries[0]
        _prepare_for_reads()
        # No key has been lent yet, so what is frozen here is public; the worker waits for no one meanwhile.
        heap.freeze_public()
        loop = asyncio.new_event_loop()
        scope.callback(loop.close)
        try:
            write_message(answers, {"kind": "ready", "generation": authority.generation.logical_generation})
            while True:
                message = read_message(requests)
                if message.get("kind") == "return":
                    return_key_session_loan()
                    # What reads kept under the key ends with it, as the worker's own memory does.
                    memory.close()
                    # What a session's reads left frozen is returned to the collector with the key.
                    heap.release()
                    heap.freeze_public()
                    continue
                key = read_frame(requests, maximum=64)
                declined.for_good = False
                try:
                    result = _read(
                        message,
                        key,
                        registry,
                        authority,
                        fixed_clock_instant,
                        loop,
                        bucket_id,
                        storage_root,
                        declined,
                        callers,
                    )
                finally:
                    key[:] = bytes(len(key))
                    callers.clear()
                if result is None:
                    write_message(answers, {"kind": "declined", "lasting": declined.for_good})
                else:
                    phases, no_effect, payload = result
                    write_message(answers, {"kind": "answer", "phases": phases, "no_effect": no_effect})
                    write_frame(answers, payload)
                # The answer is with the worker and no read runs here until its next one.
                heap.freeze_grown()
        except SecondProcessClosedError:
            return 0


def _read(
    message: dict[str, object],
    key: bytearray,
    registry: OperationRegistry,
    authority: PinnedAuthorityOperation,
    fixed_clock_instant: datetime | None,
    loop: asyncio.AbstractEventLoop,
    bucket_id: str,
    storage_root: Path,
    declined: _Declined,
    callers: dict[OperationIdentity, OperationExecutionCaller],
) -> tuple[list[str], bool, bytes] | None:
    """Run one read's registered executor, or decline it."""
    try:
        identity = OperationIdentity.model_validate_json(text(message, "identity"))
        definition = registry.lookup(identity.definition_id)
        executor = definition.executor_factory.create()
        if not reads_elsewhere(definition, executor):
            declined.for_good = True
            return None
        language, caller = message.get("language"), message.get("caller")
        if (language is not None and type(language) is not str) or (caller is not None and type(caller) is not str):
            raise SecondProcessClosedError
        if caller is not None:
            callers[identity] = _CALLER.validate_json(caller, strict=True)
        request = OperationRequest(
            definition_id=identity.definition_id,
            subject_ref=identity.subject_ref,
            payload=definition.request_type.model_validate_json(text(message, "payload"), strict=True),
        )
        adopt_key_session_loan(
            KeySessionLoan(
                dek=bytes(key),
                opened_at=datetime.fromisoformat(text(message, "opened_at")),
                deadline=datetime.fromisoformat(text(message, "deadline")),
            ),
            bucket_id=bucket_id,
            storage_root=storage_root,
        )
        adopt_profile_output_language(None if language is None else OutputLanguage(language))
        context = _ReadContext(identity, authority, declined)
        with validating_governed_facts(authority):
            returned = loop.run_until_complete(
                fixed_clock_application_work(fixed_clock_instant, executor.execute(request, context))
            )
        operands, effects = context.read_operands, context.read_events.effects
        # A refusal an executor returns as evidence is settled by the worker's supervisor, never read as a result.
        if operands.references != [returned] or effects not in ([], [OperationEffect.NONE]):
            return None
        return context.read_events.phases, bool(effects), operands.stored[0]
    except SecondProcessClosedError:
        raise
    except Exception as error:
        _LOGGER.debug("second process declined a read error_type=%s", type(error).__name__)
        return None
