"""Lease-recovery and resumable-operation reconciliation stages."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, TypeIs, override

from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction

from ...core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from . import supervisor_context
from .authorization import invoke_authorized
from .errors import OperationDeclarationError
from .execution_context import DefinitionBoundContext
from .interactions import OperationConsumedInteraction, OperationPendingInteraction
from .model_runs import operation_model_run_port, run_with_model_runs
from .models import (
    OperationId,
    OperationReconciliationOutcome,
    OperationRequest,
    OperationTerminalReceipt,
)
from .operation_definition import OperationDefinition
from .owner import OperationResumableExecutor
from .persistence.events import OperationReconciliationEvent, OperationTerminalEvent
from .persistence.journal import OperationPersistedSnapshot
from .persistence.leases import (
    OperationLeaseDisposition,
    OperationLeaseObservation,
    OperationLeaseObservationDisposition,
    OperationLeaseResult,
    OperationOwnerLease,
)
from .registry import OperationReconciliationPolicy
from .secret_submission import BoundEphemeralSecretAccess
from .settlement_snapshot import log_settlement, settlement_successor
from .supervisor_execution import fixed_clock_application_work
from .supervisor_host import SupervisorHost
from .supervisor_lease import declared_lease_scope_reference
from .supervisor_snapshot import SnapshotAdvance
from .write_turn import WriteTurnScope, write_turn_scope

if TYPE_CHECKING:
    pass


def _exact_takeover(claimed: OperationLeaseResult, candidate: OperationOwnerLease) -> bool:
    return claimed.disposition is OperationLeaseDisposition.TAKEN_OVER and claimed.current == candidate


def _lapsed_lease(observed: OperationLeaseObservation, now: datetime, grace: timedelta) -> OperationOwnerLease | None:
    current = observed.current
    return (
        current
        if observed.disposition is OperationLeaseObservationDisposition.EXPIRED
        and current is not None
        and now >= current.expires_at + grace
        else None
    )


def _is_resumable_executor(executor: object) -> TypeIs[OperationResumableExecutor[BaseModel]]:
    """Report whether the executor structurally declares the durable resume contract."""
    return isinstance(executor, OperationResumableExecutor)


class SupervisorReconciliationMixin(SupervisorHost):
    """Own takeover, checkpoint validation, resume, and interruption paths."""

    async def reconcile(self, operation_id: OperationId) -> OperationPersistedSnapshot:
        """Recover one startup entry only through its durable owner evidence.

        A terminal entry needs no recovery of its own, but a process that died
        inside its settlement can leave the conflict lease behind; that
        leftover is released so the subject does not stay held forever.
        """
        snapshot = await self.inspect(operation_id)
        if snapshot.lifecycle is OperationLifecycle.TERMINAL:
            await self._release_settled_leftover_lease(snapshot)
            return snapshot
        definition = self._require_pinned_definition(snapshot)
        observed, now = await self._inspect_reconciliation_lease(operation_id, snapshot)
        if observed.disposition is OperationLeaseObservationDisposition.ACTIVE:
            raise ValueError("operation has active owner")
        if observed.disposition is OperationLeaseObservationDisposition.ABSENT:
            return await self._reconcile_absent_lease(operation_id, snapshot, now)
        if observed.disposition is not OperationLeaseObservationDisposition.EXPIRED or observed.current is None:
            raise ValueError("operation lease observation cannot establish startup reconciliation ownership")
        return await self._reconcile_expired_lease(operation_id, snapshot, definition, observed.current, now)

    async def settle_lapsed(self, operation_id: OperationId, *, grace: timedelta) -> OperationPersistedSnapshot | None:
        """Settle an operation whose owner stopped renewing its lease more than ``grace`` ago.

        Nothing else would ever settle it: its owner is gone, and its submitter
        may never come back to continue it. A live owner renews its lease, so an
        active lease is left alone, and ``grace`` gives a returning submitter
        time to continue through :meth:`reconcile` first. The settlement is
        ``INTERRUPTED``; the effect is ``NONE`` only when no executor was
        entered, otherwise ``UNKNOWN``. It needs neither the executor nor a
        reproducible definition contract, so an operation left by an older
        build settles too. Returns ``None`` when the operation is not lapsed.
        """
        snapshot = await self._journal.load(operation_id)
        if snapshot.lifecycle is OperationLifecycle.TERMINAL:
            await self._release_settled_leftover_lease(snapshot)
            return snapshot
        observed, now = await self._inspect_reconciliation_lease(operation_id, snapshot)
        candidate = self._candidate(snapshot.identity, now)
        lapsed = _lapsed_lease(observed, now, grace)
        if lapsed is not None and (lapsed.owner_id, lapsed.token) != (self._owner_id, self._lease_token):
            claimed = await self._leases.compare_and_swap(lapsed, candidate, observed_at=now)
            if not _exact_takeover(claimed, candidate):
                return None
        elif observed.disposition is OperationLeaseObservationDisposition.ABSENT or lapsed is not None:
            claimed = await self._claim_own_or_absent_lease(operation_id, lapsed, candidate, now)
            if claimed is None:
                return None
        else:
            return None
        receipt = OperationTerminalReceipt(
            identity=snapshot.identity,
            revision=snapshot.revision + 1,
            condition=OperationTerminalCondition.INTERRUPTED,
            effect=snapshot.interruption_effect,
            settled_at=now,
        )
        events = (
            OperationReconciliationEvent(
                identity=snapshot.identity,
                revision=receipt.revision,
                sequence=snapshot.event_cursor + 1,
                timestamp=now,
                code="operation.reconciliation",
                outcome=OperationReconciliationOutcome.ORPHANED,
                lease_evidence_ref=claimed.evidence_ref,
            ),
            OperationTerminalEvent(
                identity=snapshot.identity,
                revision=receipt.revision,
                sequence=snapshot.event_cursor + 2,
                timestamp=now,
                code="operation.terminal",
                receipt=receipt,
            ),
        )
        successor = settlement_successor(snapshot, receipt, events)
        try:
            await self._journal.commit_settlement(successor, expected_revision=snapshot.revision, lease=candidate)
        except BaseException:
            # The journal moved on under its owner; give the subject back rather than hold it.
            await self._leases.release(candidate, observed_at=now)
            raise
        self._leases_by_operation.pop(operation_id, None)
        log_settlement(receipt, cause="owner_lapsed")
        self._notify_durable_change(successor)
        return successor

    async def _claim_own_or_absent_lease(
        self,
        operation_id: OperationId,
        lapsed: OperationOwnerLease | None,
        candidate: OperationOwnerLease,
        now: datetime,
    ) -> OperationLeaseResult | None:
        # This supervisor cannot take over a lease it holds itself: it gives its
        # own lapsed lease back first, exactly, and claims the subject afresh.
        if lapsed is not None:
            await self._leases.release(lapsed, observed_at=now)
            self._leases_by_operation.pop(operation_id, None)
        claimed = await self._leases.acquire(candidate, observed_at=now)
        if claimed.disposition is not OperationLeaseDisposition.ACQUIRED or claimed.current != candidate:
            return None
        return claimed

    async def _inspect_reconciliation_lease(
        self,
        operation_id: OperationId,
        snapshot: OperationPersistedSnapshot,
    ) -> tuple[OperationLeaseObservation, datetime]:
        """Observe the operation's conflict lease at one reconciliation instant."""
        scope_ref = declared_lease_scope_reference(self.registry, snapshot.identity)
        now = self._clock()
        observed = await self._leases.inspect(scope_ref, operation_id, observed_at=now)
        return observed, now

    async def _reconcile_absent_lease(
        self,
        operation_id: OperationId,
        snapshot: OperationPersistedSnapshot,
        now: datetime,
    ) -> OperationPersistedSnapshot:
        """Classify a record whose owner lease disappeared before recovery."""
        acquired = await self._leases.acquire(self._candidate(snapshot.identity, now), observed_at=now)
        if acquired.disposition is not OperationLeaseDisposition.ACQUIRED or acquired.current is None:
            raise ValueError("operation orphan lease acquisition was refused")
        self._leases_by_operation[operation_id] = acquired.current
        effect = (
            OperationEffect.NONE
            if snapshot.secret_requirement is not None and snapshot.executor_entered_at is None
            else OperationEffect.UNKNOWN
        )
        return await self._interrupt_reconciliation(
            snapshot,
            outcome=OperationReconciliationOutcome.ORPHANED,
            lease_evidence_ref=acquired.evidence_ref,
            effect=effect,
        )

    async def _reconcile_expired_lease(
        self,
        operation_id: OperationId,
        snapshot: OperationPersistedSnapshot,
        definition: OperationDefinition,
        predecessor: OperationOwnerLease,
        now: datetime,
    ) -> OperationPersistedSnapshot:
        """Take over an expired lease and classify the durable operation state."""
        resume_checkpoint = self._resume_checkpoint_for_reconciliation(snapshot, definition)
        if resume_checkpoint is not None and self._execution_authority is not None:
            payload = await self._resolve_request_payload(snapshot, definition)
            await self._execution_authority.require(
                identity=snapshot.identity,
                request=OperationRequest(
                    definition_id=snapshot.identity.definition_id,
                    subject_ref=snapshot.identity.subject_ref,
                    payload=payload,
                    idempotency_key=None,
                    omit_failure_detail=snapshot.omit_failure_detail,
                ),
                action=AccessAction.RESUME,
            )
        takeover = self._candidate(snapshot.identity, now)
        taken_over = await self._leases.compare_and_swap(predecessor, takeover, observed_at=now)
        if taken_over.disposition is not OperationLeaseDisposition.TAKEN_OVER or taken_over.current != takeover:
            raise ValueError("operation expired owner lease takeover was refused")
        self._leases_by_operation[operation_id] = takeover
        if predecessor.operation_id != operation_id:
            return await self._interrupt_reconciliation(
                snapshot,
                outcome=OperationReconciliationOutcome.ORPHANED,
                lease_evidence_ref=taken_over.evidence_ref,
            )
        return await self._reconcile_taken_over_operation(
            snapshot,
            definition,
            resume_checkpoint,
            lease_evidence_ref=taken_over.evidence_ref,
        )

    def _resume_checkpoint_for_reconciliation(
        self,
        snapshot: OperationPersistedSnapshot,
        definition: OperationDefinition,
    ) -> OperationPendingInteraction | OperationConsumedInteraction | None:
        """Select the latest valid durable checkpoint in its established priority order."""
        checkpoint = snapshot.pending_interaction
        continuation = snapshot.consumed_interactions[-1] if snapshot.consumed_interactions else None
        if definition.reconciliation_policy is not OperationReconciliationPolicy.RESUME_FROM_CHECKPOINT:
            return None
        if checkpoint is not None and self._is_valid_resume_checkpoint(snapshot, checkpoint, definition):
            return checkpoint
        if continuation is not None and self._is_valid_resume_continuation(snapshot, continuation, definition):
            return continuation
        return None

    async def _reconcile_taken_over_operation(
        self,
        snapshot: OperationPersistedSnapshot,
        definition: OperationDefinition,
        resume_checkpoint: OperationPendingInteraction | OperationConsumedInteraction | None,
        *,
        lease_evidence_ref: str,
    ) -> OperationPersistedSnapshot:
        """Apply the lifecycle-specific recovery policy after durable takeover."""
        if definition.transient_financial_operand is not None:
            return await self._interrupt_reconciliation(
                snapshot,
                outcome=OperationReconciliationOutcome.INTERRUPTED,
                lease_evidence_ref=lease_evidence_ref,
            )
        if snapshot.lifecycle is OperationLifecycle.CREATED:
            if snapshot.secret_requirement is not None and snapshot.executor_entered_at is None:
                return await self._interrupt_reconciliation(
                    snapshot,
                    outcome=OperationReconciliationOutcome.INTERRUPTED,
                    lease_evidence_ref=lease_evidence_ref,
                    effect=OperationEffect.NONE,
                )
            return await self._record_reconciliation(
                snapshot,
                outcome=OperationReconciliationOutcome.RECOVERED,
                lease_evidence_ref=lease_evidence_ref,
            )
        if resume_checkpoint is None:
            return await self._interrupt_reconciliation(
                snapshot,
                outcome=OperationReconciliationOutcome.INTERRUPTED,
                lease_evidence_ref=lease_evidence_ref,
            )
        resumed = await self._record_reconciliation(
            snapshot,
            outcome=OperationReconciliationOutcome.RESUMED,
            lease_evidence_ref=lease_evidence_ref,
        )
        if isinstance(resume_checkpoint, OperationConsumedInteraction):
            # Recovery acknowledges durable takeover before an already-approved
            # continuation waits on external input. The existing supervisor task
            # owns execution, lease renewal, settlement and shutdown.
            self.schedule_continuation(resumed, definition, resume_checkpoint)
            return resumed
        return await self._resume_from_checkpoint(resumed, definition, resume_checkpoint)

    @staticmethod
    def _is_valid_resume_checkpoint(
        snapshot: OperationPersistedSnapshot,
        checkpoint: OperationPendingInteraction | None,
        definition: OperationDefinition,
    ) -> bool:
        """Accept only the exact persisted interaction checkpoint contract."""
        return (
            snapshot.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            and checkpoint is not None
            and checkpoint.request.identity == snapshot.identity
            and checkpoint.request.revision <= snapshot.revision
            and checkpoint.request.interaction_id
            not in {item.interaction_id for item in snapshot.consumed_interactions}
            and checkpoint.request.kind in definition.interaction_kinds
        )

    @staticmethod
    def _is_valid_resume_continuation(
        snapshot: OperationPersistedSnapshot,
        continuation: OperationConsumedInteraction | None,
        definition: OperationDefinition,
    ) -> bool:
        """Accept only the latest consumed-but-unsettled durable continuation."""
        return (
            snapshot.lifecycle is OperationLifecycle.RUNNING
            and snapshot.pending_interaction is None
            and continuation is not None
            and continuation.checkpoint.request.identity == snapshot.identity
            and continuation.checkpoint.request.interaction_id == continuation.interaction_id
            and continuation.checkpoint.request.kind in definition.interaction_kinds
        )

    @override
    async def _resume_from_checkpoint(
        self,
        snapshot: OperationPersistedSnapshot,
        definition: OperationDefinition,
        checkpoint: OperationPendingInteraction | OperationConsumedInteraction,
    ) -> OperationPersistedSnapshot:
        """Re-enter one registered executor from its declared durable checkpoint."""
        resumable_executor = definition.executor_factory.create()
        if not _is_resumable_executor(resumable_executor):
            raise ValueError("checkpoint reconciliation executor is not resumable")
        payload = await self._resolve_request_payload(snapshot, definition)
        request = OperationRequest(
            definition_id=snapshot.identity.definition_id,
            subject_ref=snapshot.identity.subject_ref,
            payload=payload,
            idempotency_key=None,
            omit_failure_detail=snapshot.omit_failure_detail,
        )
        context = self._build_context(snapshot)
        executor_context = supervisor_context.SupervisorExecutorContext(
            context=context,
            authority_operation=self._authority_operation,
            operands=self._operands_for(snapshot.identity.operation_id),
            ephemeral_secret=BoundEphemeralSecretAccess(
                requirement=snapshot.secret_requirement,
                broker=self._ephemeral_secrets,
                clock=self._clock,
            ),
            clock=self._clock,
            response_authority_issuer=self._response_authority_issuer,
            response_token_factory=self._response_token_factory,
        )
        self._contexts[snapshot.identity.operation_id] = context
        try:
            with validating_governed_facts(self._authority_operation):
                result_ref = await self._execute_with_deadlines(
                    identity=snapshot.identity,
                    context=context,
                    executor=self._write_turns.run(
                        write_turn_scope(definition),
                        invoke_authorized(
                            self._execution_authority,
                            identity=snapshot.identity,
                            request=request,
                            action=AccessAction.RESUME,
                            executor=lambda: run_with_model_runs(
                                operation_model_run_port(self._execution_authority, snapshot.identity),
                                fixed_clock_application_work(
                                    self._fixed_clock_instant,
                                    resumable_executor.resume(request, checkpoint, executor_context),
                                ),
                            ),
                        ),
                    ),
                )
        except OperationDeclarationError:
            raise
        except Exception as error:
            return await self._settle_executor_failure(context.snapshot, error)
        return await self._settle_returned_result(context.snapshot, result_ref)

    @override
    def _build_context(self, snapshot: OperationPersistedSnapshot) -> DefinitionBoundContext:
        scope = write_turn_scope(self._require_pinned_definition(snapshot))
        return DefinitionBoundContext(
            snapshot=snapshot,
            registry=self.registry,
            operands=self._operands_for(snapshot.identity.operation_id),
            clock=self._clock,
            resources=self._resources,
            advance=self._advance,
            acknowledge_cancellation=self._acknowledge_cancellation,
            set_cancellation_deferred=self.set_cancellation_deferred,
            execution_authority=self._execution_authority,
            section_turns=self._write_turns if scope is WriteTurnScope.SECTION else None,
        )

    async def _record_reconciliation(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        outcome: OperationReconciliationOutcome,
        lease_evidence_ref: str,
    ) -> OperationPersistedSnapshot:
        event = OperationReconciliationEvent(
            identity=snapshot.identity,
            revision=0,
            sequence=1,
            timestamp=self._clock(),
            code="operation.reconciliation",
            outcome=outcome,
            lease_evidence_ref=lease_evidence_ref,
        )
        pending = snapshot.pending_interaction
        if pending is not None:
            pending = pending.model_copy(
                update={"request": pending.request.model_copy(update={"revision": snapshot.revision + 1})}
            )
        return await self._advance(
            snapshot,
            SnapshotAdvance(lifecycle=snapshot.lifecycle, events=(event,), pending=pending),
        )

    async def _interrupt_reconciliation(
        self,
        snapshot: OperationPersistedSnapshot,
        *,
        outcome: OperationReconciliationOutcome,
        lease_evidence_ref: str,
        effect: OperationEffect = OperationEffect.UNKNOWN,
    ) -> OperationPersistedSnapshot:
        definition = self._require_pinned_definition(snapshot)
        if definition.transient_financial_operand is not None:
            if snapshot.executor_entered_at is None:
                effect = OperationEffect.NONE
            elif snapshot.financial_requirement is not None and self._typed_financial_operands is not None:
                proof = await self._typed_financial_operands.reconcile(
                    snapshot.financial_requirement,
                    definition.transient_financial_operand,
                )
                effect = proof.effect
            else:
                effect = OperationEffect.UNKNOWN
        classified = await self._record_reconciliation(
            snapshot,
            outcome=outcome,
            lease_evidence_ref=lease_evidence_ref,
        )
        receipt = OperationTerminalReceipt(
            identity=classified.identity,
            revision=classified.revision + 1,
            condition=OperationTerminalCondition.INTERRUPTED,
            effect=effect,
            settled_at=self._clock(),
        )
        return await self.settle(classified.identity.operation_id, receipt)
