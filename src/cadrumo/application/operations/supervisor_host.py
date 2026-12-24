"""Attribute and collaborator contract shared by the operation supervisor mixins.

:class:`~application.operations.supervisor.OperationSupervisor` composes the
execution, settlement, reconciliation and lease mixins. Each mixin calls
collaborators defined by its siblings, so they all inherit this one declaration
of the composed host instead of each restating the part it happens to use.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from ...core.async_cleanup import AsyncCloseable
    from ...core.hex import Hex64Str
    from ...core.operations import (
        OperationCancellation,
        OperationDeadline,
        OperationDurability,
        OperationTerminalCondition,
    )
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from .authorization import OperationExecutionAuthority
    from .capabilities import OperationRequestStoragePolicy
    from .drain import OperationDrainResult
    from .execution_context import DefinitionBoundContext
    from .interactions import (
        OperationApplyResponse,
        OperationConsumedInteraction,
        OperationPendingInteraction,
        OperationRejectResponse,
    )
    from .models import (
        OperationId,
        OperationIdentity,
        OperationRequest,
        OperationTerminalReceipt,
    )
    from .operation_definition import OperationDefinition
    from .persistence.idempotency import OperationIdempotencyClaim
    from .persistence.journal import (
        OperationJournal,
        OperationLeaseRepository,
        OperationPersistedSnapshot,
        OperationSecureReferenceStore,
    )
    from .persistence.leases import OperationLeaseToken, OperationOwnerLease
    from .projection_services import OperationResponseAuthorityIssuer
    from .provenance import OperationAdmissionProvenance
    from .refusal_evidence import OperationExecutorResult
    from .registry import OperationPublicDefinitionContractV1, OperationRegistry
    from .second_process_read import SecondProcessReads
    from .secret_submission import EphemeralSecretBroker, OperationSecretRequirement
    from .supervisor_snapshot import SnapshotAdvance
    from .typed_financial_operand_submission import OperationTypedFinancialOperandBroker
    from .write_turn import WriteTurns


class SupervisorHost:
    """The composed supervisor surface every stage mixin may rely on."""

    if TYPE_CHECKING:
        registry: OperationRegistry
        _execution_authority: OperationExecutionAuthority | None
        _authority_operation: PinnedAuthorityOperation
        _journal: OperationJournal
        _leases: OperationLeaseRepository
        _owner_id: Hex64Str
        _lease_token: OperationLeaseToken
        _operands: OperationSecureReferenceStore | None
        _clock: Callable[[], datetime]
        _fixed_clock_instant: datetime | None
        _second_process_reads: SecondProcessReads | None
        _write_turns: WriteTurns
        _execution_timeout: timedelta | None
        _cleanup_timeout: timedelta | None
        _response_authority_issuer: OperationResponseAuthorityIssuer | None
        _response_token_factory: Callable[[], str]
        _leases_by_operation: dict[OperationId, OperationOwnerLease]
        _contexts: dict[OperationId, DefinitionBoundContext]
        _executor_tasks: dict[OperationId, asyncio.Task[OperationExecutorResult]]
        _stalled_operations: set[OperationId]
        _continuation_tasks: dict[OperationId, asyncio.Task[OperationPersistedSnapshot]]
        _settlement_tasks: dict[OperationId, asyncio.Task[OperationPersistedSnapshot]]
        _accepting_admissions: bool
        _admissions: dict[asyncio.Task[object], OperationId]
        _drain_tasks: dict[OperationId, set[asyncio.Task[object]]]
        _drain_close_tasks: dict[OperationId, asyncio.Task[None]]
        _drain_settlements: dict[OperationId, asyncio.Task[OperationPersistedSnapshot]]
        _durable_change_events: dict[OperationId, asyncio.Event]
        _durable_revisions: dict[OperationId, int]
        _ephemeral_secrets: EphemeralSecretBroker
        _typed_financial_operands: OperationTypedFinancialOperandBroker | None
        _resources: dict[OperationId, list[AsyncCloseable]]
        _cleanup_tasks: dict[OperationId, asyncio.Task[None]]

        @staticmethod
        def _validate_request_payload(payload: BaseModel, request_type: type[BaseModel]) -> None: ...

        def _operands_for(self, operation_id: OperationId) -> OperationSecureReferenceStore | None: ...

        def _register_durability(self, identity_operation_id: OperationId, durability: OperationDurability) -> None: ...

        def _abandon_durability(self, identity_operation_id: OperationId) -> None: ...

        def _candidate(self, identity: OperationIdentity, now: datetime) -> OperationOwnerLease: ...

        def _lease_lock(self, operation_id: OperationId) -> asyncio.Lock: ...

        async def _resolve_idempotency(self, claim: OperationIdempotencyClaim | None) -> OperationId | None: ...

        async def _acquire_submission_lease(
            self,
            candidate: OperationOwnerLease,
            *,
            claim: OperationIdempotencyClaim | None,
        ) -> OperationId | None: ...

        async def _release_settled_leftover_lease(self, snapshot: OperationPersistedSnapshot) -> None: ...

        async def _release_exact_lease(self, lease: OperationOwnerLease, *, observed_at: datetime) -> None: ...

        async def _require_owned_lease_unlocked(
            self,
            identity: OperationIdentity,
            now: datetime,
        ) -> OperationOwnerLease: ...

        async def inspect(self, operation_id: OperationId) -> OperationPersistedSnapshot:
            """Return the current persisted snapshot of one operation."""
            ...

        async def request_cancel(
            self,
            operation_id: OperationId,
            *,
            expected_revision: int | None = None,
        ) -> OperationPersistedSnapshot:
            """Request cooperative cancellation of one operation, optionally at an exact revision."""
            ...

        def _require_cleanup_timeout(self, cancellation: OperationCancellation) -> None: ...

        def _build_context(self, snapshot: OperationPersistedSnapshot) -> DefinitionBoundContext: ...

        async def _settle_financial_operand_custody(self, operation_id: OperationId) -> None: ...

        async def settle(
            self,
            operation_id: OperationId,
            receipt: OperationTerminalReceipt,
        ) -> OperationPersistedSnapshot:
            """Persist the terminal receipt that settles one operation."""
            ...

        def _validate_cancelled_settlement(self, snapshot: OperationPersistedSnapshot) -> None: ...

        async def _renew_while_executing[ResultT](
            self,
            *,
            identity: OperationIdentity,
            executor: Coroutine[None, None, ResultT],
            stall_bound: timedelta | None = None,
        ) -> ResultT: ...

        @staticmethod
        async def _wait_for_executor_or_deadline(
            executor_task: asyncio.Task[OperationExecutorResult], deadline: datetime, now: datetime
        ) -> None: ...

        @staticmethod
        def _acknowledged_cancellation_condition(
            snapshot: OperationPersistedSnapshot,
        ) -> OperationTerminalCondition: ...

        async def _escalate_cleanup_deadline(self, operation_id: OperationId) -> OperationPersistedSnapshot: ...

        def _notify_durable_change(self, snapshot: OperationPersistedSnapshot) -> None: ...

        async def _resume_from_checkpoint(
            self,
            snapshot: OperationPersistedSnapshot,
            definition: OperationDefinition,
            checkpoint: OperationPendingInteraction | OperationConsumedInteraction,
        ) -> OperationPersistedSnapshot: ...

        def _continuation_completed(self, task: asyncio.Task[OperationPersistedSnapshot]) -> None: ...

        def _settlement_completed(self, task: asyncio.Task[OperationPersistedSnapshot]) -> None: ...

        async def _settle_stalled_executor(self, operation_id: OperationId) -> OperationPersistedSnapshot: ...

        async def _execute_and_settle(
            self,
            *,
            operation_id: OperationId,
            context: DefinitionBoundContext,
            executor: Coroutine[None, None, OperationExecutorResult],
        ) -> OperationPersistedSnapshot: ...

        async def settled(self, operation_id: OperationId) -> OperationPersistedSnapshot:
            """Return the snapshot of one started operation once it has settled."""
            ...

        async def submit[RequestPayloadT: BaseModel](
            self,
            request: OperationRequest[RequestPayloadT],
            *,
            operation_id: OperationId | None = None,
            provenance: OperationAdmissionProvenance | None = None,
        ) -> OperationId:
            """Admit one typed registered-operation request and return its operation id."""
            ...

        async def _authorize_submission[RequestPayloadT: BaseModel](
            self,
            request: OperationRequest[RequestPayloadT],
            *,
            operation_id: OperationId | None,
            provenance: OperationAdmissionProvenance | None,
        ) -> tuple[OperationDefinition, OperationPublicDefinitionContractV1, OperationIdentity, datetime]: ...

        def _submission_request_reference[RequestPayloadT: BaseModel](
            self,
            request: OperationRequest[RequestPayloadT],
            definition: OperationDefinition,
            *,
            operation_id: OperationId,
        ) -> tuple[OperationRequestStoragePolicy, str, str | None]: ...

        async def _store_admitted_request[RequestPayloadT: BaseModel](
            self,
            request: OperationRequest[RequestPayloadT],
            now: datetime,
            *,
            operation_id: OperationId,
            request_storage: OperationRequestStoragePolicy,
            request_reference: str,
            provenance: OperationAdmissionProvenance | None,
        ) -> str | None: ...

        @staticmethod
        def _submission_secret_requirement(
            definition: OperationDefinition,
            identity: OperationIdentity,
            now: datetime,
        ) -> OperationSecretRequirement | None: ...

        async def _persist_submission[RequestPayloadT: BaseModel](
            self,
            *,
            request: OperationRequest[RequestPayloadT],
            definition_contract: OperationPublicDefinitionContractV1,
            identity: OperationIdentity,
            now: datetime,
            request_storage: OperationRequestStoragePolicy,
            request_reference: str,
            credential_free_request_json: str | None,
            secret_requirement: OperationSecretRequirement | None,
            provenance: OperationAdmissionProvenance | None,
        ) -> OperationId: ...

        async def drain(self, timeout: timedelta) -> OperationDrainResult:
            """Stop admissions and wait up to the timeout for owned operations to close."""
            ...

        async def shutdown(self) -> OperationDrainResult:
            """Close within the default bound and report any remaining ownership."""
            ...

        def _schedule_drain_settlement_closes(self, deadline: float) -> None: ...

        async def _await_pending_drain_tasks(self, deadline: float) -> None: ...

        async def _cancel_pending_drain_tasks(self, deadline: float) -> None: ...

        def _drain_operation_ids(self) -> tuple[tuple[OperationId, ...], tuple[OperationId, ...]]: ...

        def _capture_drain_tasks(self) -> None: ...

        def _pending_drain_tasks(self) -> set[asyncio.Task[object]]: ...

        def _requires_recovery(self, operation_id: OperationId, tasks: set[asyncio.Task[object]]) -> bool: ...

        @staticmethod
        def _drain_close_completed(task: asyncio.Task[None]) -> None: ...

        async def _close_unsettled(
            self,
            operation_id: OperationId,
            settlement: asyncio.Task[OperationPersistedSnapshot],
            deadline: float,
        ) -> None: ...

        def _require_pinned_definition(self, snapshot: OperationPersistedSnapshot) -> OperationDefinition: ...

        async def _load_pinned_snapshot(self, operation_id: OperationId) -> OperationPersistedSnapshot: ...

        async def start(self, operation_id: OperationId) -> OperationPersistedSnapshot:
            """Admit one owned operation executor and return its running snapshot."""
            ...

        async def submit_ephemeral_secret(
            self,
            requirement: OperationSecretRequirement,
            secret: bytearray,
        ) -> None:
            """Accept the mutable secret for one secret requirement of the operation."""

        async def _resolve_request_payload(
            self,
            snapshot: OperationPersistedSnapshot,
            definition: OperationDefinition,
        ) -> BaseModel: ...

        async def _settle_pre_entry_secret_wait(
            self,
            snapshot: OperationPersistedSnapshot,
            condition: OperationTerminalCondition,
        ) -> OperationPersistedSnapshot: ...

        async def _settle_executor_failure(
            self,
            snapshot: OperationPersistedSnapshot,
            error: Exception,
        ) -> OperationPersistedSnapshot: ...

        async def _advance(
            self,
            snapshot: OperationPersistedSnapshot,
            advance: SnapshotAdvance,
            *,
            discard_ephemeral_secret: bool = False,
        ) -> OperationPersistedSnapshot: ...

        @staticmethod
        def _executor_failure_diagnostic_reference(
            snapshot: OperationPersistedSnapshot,
            error: Exception,
        ) -> str: ...

        def _execution_deadline_for(self, deadline_capability: OperationDeadline) -> datetime | None: ...

        async def _execute_with_deadlines(
            self,
            *,
            identity: OperationIdentity,
            context: DefinitionBoundContext,
            executor: Coroutine[None, None, OperationExecutorResult],
        ) -> OperationExecutorResult: ...

        async def _request_expired_entry_cancellation(
            self,
            identity: OperationIdentity,
            entry: OperationPersistedSnapshot,
        ) -> None: ...

        async def _watch_execution_deadline(
            self,
            identity: OperationIdentity,
            snapshot: OperationPersistedSnapshot,
            executor_task: asyncio.Task[OperationExecutorResult],
            now: datetime,
        ) -> bool: ...

        async def _watch_cleanup_deadline(
            self,
            identity: OperationIdentity,
            context: DefinitionBoundContext,
            snapshot: OperationPersistedSnapshot,
            executor_task: asyncio.Task[OperationExecutorResult],
            now: datetime,
        ) -> bool: ...

        async def _settle_returned_result(
            self,
            snapshot: OperationPersistedSnapshot,
            result_ref: OperationExecutorResult,
        ) -> OperationPersistedSnapshot: ...

        async def await_terminal(self, operation_id: OperationId) -> OperationPersistedSnapshot:
            """Wait for one operation to reach a terminal snapshot."""
            ...

        async def respond(
            self,
            response: OperationApplyResponse | OperationRejectResponse,
        ) -> OperationConsumedInteraction:
            """Consume one pending interaction response and resume the operation when its policy permits."""
            ...

        def schedule_continuation(
            self,
            snapshot: OperationPersistedSnapshot,
            definition: OperationDefinition,
            continuation: OperationConsumedInteraction,
        ) -> None:
            """Schedule the operation's continuation after a consumed interaction."""

        async def _acknowledge_cancellation(
            self,
            context_snapshot: OperationPersistedSnapshot,
        ) -> OperationPersistedSnapshot: ...

        async def set_cancellation_deferred(
            self,
            context_snapshot: OperationPersistedSnapshot,
            deferred: bool,
        ) -> OperationPersistedSnapshot:
            """Persist whether cancellation of the operation is deferred and return the updated snapshot."""
            ...

        async def _cancel_pre_entry_secret(
            self,
            snapshot: OperationPersistedSnapshot,
        ) -> OperationPersistedSnapshot | None: ...

        def _validate_executor_stopped_for_settlement(
            self,
            snapshot: OperationPersistedSnapshot,
            condition: OperationTerminalCondition,
        ) -> None: ...
