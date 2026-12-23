"""The second process of a profile worker: it runs the worker's pure reads and nothing else.

Its worker starts it with its own command line, lends it the profile key for
each read and tells it when to give the key back. It composes the same
registry over the same pinned authority, but its supervisor admits nothing:
it has no runtime channel, no journal of its own acts and no session. It
answers a read only by running that read's registered executor against a
context that can publish phases, store one result and declare no effect.
Whatever else an executor asks of the context, or any failure, is a decline,
and the worker then runs the read itself.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, ExitStack
from datetime import datetime
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.master_key.lent_key_session import (
    KeySessionLoan,
    adopt_key_session_loan,
    return_key_session_loan,
)
from cadrumo.adapters.persistence.storage.master_key.profile_worker_binding import profile_worker_binding
from cadrumo.application.operations.events import OperationEventCode, OperationLogSeverity
from cadrumo.application.operations.models import (
    OperationDiagnosticReference,
    OperationIdentity,
    OperationRequest,
    OperationRevision,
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
from cadrumo.core.config import override_settings
from cadrumo.core.hashing import sha256_hex
from cadrumo.core.identity.digest import ContentDigest
from cadrumo.core.logging import configure_logging, get_logger
from cadrumo.core.operations import OperationEffect
from cadrumo.core.operator_progress import OperatorDisplayCode
from cadrumo.core.storage_environment import withheld_child_settings
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity

from .second_process_frames import SecondProcessClosedError, read_frame, read_message, text, write_frame, write_message

_LOGGER = get_logger(__name__)


class _DeclinedError(Exception):
    """The executor asked for something only its worker has."""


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

    def __init__(self) -> None:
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
        raise _DeclinedError

    async def log(
        self,
        *,
        code: OperationEventCode,
        severity: OperationLogSeverity,
        diagnostic_ref: OperationDiagnosticReference | None = None,
    ) -> None:
        raise _DeclinedError

    async def notice(
        self,
        notice_code: OperationEventCode,
        *,
        display_code: OperatorDisplayCode | None = None,
        expires_at: datetime | None = None,
    ) -> None:
        raise _DeclinedError

    async def diagnostic(self, diagnostic_ref: OperationDiagnosticReference) -> None:
        raise _DeclinedError


class _Operands:
    """Keep the one result a read stores, serialized as the worker's own store would hold it."""

    def __init__(self) -> None:
        self.stored: list[bytes] = []

    async def put(self, operand: BaseModel, *, written_at: datetime) -> ContentDigest:
        payload = serialize_operation_operand(operand)
        self.stored.append(payload)
        return sha256_hex(payload)

    async def resolve[OperandT: BaseModel](self, reference: ContentDigest, operand_type: type[OperandT]) -> OperandT:
        raise _DeclinedError


class _ReadContext:
    """What a pure read may use of an executor context; reaching for anything else declines the read."""

    def __init__(self, identity: OperationIdentity, authority_operation: PinnedAuthorityOperation) -> None:
        self._identity = identity
        self._authority_operation = authority_operation
        self.read_events = _Events()
        self.read_operands = _Operands()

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
        raise _DeclinedError

    @property
    def cancellation(self) -> OperationCancellationScope:
        raise _DeclinedError

    @property
    def deadlines(self) -> OperationDeadlineAccess:
        raise _DeclinedError

    @property
    def ephemeral_secret(self) -> OperationEphemeralSecretAccess:
        raise _DeclinedError

    @property
    def typed_financial_operand(self) -> BoundTypedFinancialOperandAccess:
        raise _DeclinedError

    @property
    def cleanup(self) -> OperationCleanupOwner:
        raise _DeclinedError

    @property
    def interactions(self) -> OperationInteractionAccess:
        raise _DeclinedError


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
    bucket_id = str(identity.binding.profile_id)
    registries: list[OperationRegistry] = []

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
                fixed_clock_instant=fixed_clock_instant,
            )
        registry = registries[0]
        loop = asyncio.new_event_loop()
        scope.callback(loop.close)
        try:
            write_message(answers, {"kind": "ready", "generation": authority.generation.logical_generation})
            while True:
                message = read_message(requests)
                if message.get("kind") == "return":
                    return_key_session_loan()
                    continue
                key = read_frame(requests, maximum=64)
                try:
                    result = _read(
                        message, key, registry, authority, fixed_clock_instant, loop, bucket_id, storage_root
                    )
                finally:
                    key[:] = bytes(len(key))
                if result is None:
                    write_message(answers, {"kind": "declined"})
                else:
                    phases, payload = result
                    write_message(answers, {"kind": "answer", "phases": phases})
                    write_frame(answers, payload)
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
) -> tuple[list[str], bytes] | None:
    """Run one read's registered executor, or decline it."""
    try:
        identity = OperationIdentity.model_validate_json(text(message, "identity"))
        definition = registry.lookup(identity.definition_id)
        executor = definition.executor_factory.create()
        if not reads_elsewhere(definition, executor):
            return None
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
        context = _ReadContext(identity, authority)
        with validating_governed_facts(authority):
            loop.run_until_complete(
                fixed_clock_application_work(fixed_clock_instant, executor.execute(request, context))
            )
        if len(context.read_operands.stored) != 1 or context.read_events.effects != [OperationEffect.NONE]:
            return None
        return context.read_events.phases, context.read_operands.stored[0]
    except SecondProcessClosedError:
        raise
    except Exception as error:
        _LOGGER.debug("second process declined a read error_type=%s", type(error).__name__)
        return None
