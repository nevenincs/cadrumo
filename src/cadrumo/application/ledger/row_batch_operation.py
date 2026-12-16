"""Registered batch forms of ``ledger.exclude``, ``ledger.link`` and ``ledger.attach``.

Each form runs the canonical single-movement action once per named row, inside
one operation: one journal entry, one exact-profile authority check and one
encrypted per-row result. A row is written only when its movement still carries
the ``modified_at`` the person saw; every refusal the single action raises
before its write becomes that row's outcome, so one refused row never stops the
others. Every row's write is its own co-commit of movement, invoice and audit
event, exactly as the single action stores it, so an interrupted batch keeps the
rows already written and reports the operation's effect as partial.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, assert_never

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.config import override_settings
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.invoices.errors import InvoiceLinkError
from ...domain.transactions.classification_effects import takes_changes
from ...domain.transactions.enums import BusinessClassification
from ...domain.transactions.errors import TransactionNotFoundError, TransactionValidationError
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .action_ports import LedgerActionPorts, LedgerActionPortsFactory, require_exact_ledger_action_ports
from .actions_common import (
    blockers_by_source_transaction_id,
    replace_transactions_and_events,
    require_actor,
    require_recordable_reason,
    require_source_command,
    resolve_bucket_event_repository,
    resolve_transaction_repository,
    transaction_modelo_source_ids,
)
from .actions_lifecycle import reviewed_exclusion
from .actions_manual import link_manual_transaction_invoice
from .batch_update import batch_row_error_cause
from .batch_update_contracts import LEDGER_BATCH_UPDATE_MAX_ROW_MESSAGES, LedgerBatchRowCause
from .manual_update import attach_manual_transaction_evidence
from .persistence_ports import LedgerWriteRefusedBeforeWriteError
from .read_access import resolve_ledger_request_commit_access
from .row_batch_contracts import (
    LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID,
    LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID,
    LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID,
    LedgerAttachBatchRequest,
    LedgerAttachBatchRow,
    LedgerExcludeBatchRequest,
    LedgerExcludeBatchRow,
    LedgerLinkBatchRequest,
    LedgerLinkBatchRow,
    LedgerRowBatchExecutionResult,
    LedgerRowBatchOperationId,
    LedgerRowBatchRequest,
    LedgerRowBatchResult,
    LedgerRowBatchRowResult,
    row_batch_counts,
)
from .validation_messages import ledger_refusal_sentence

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ...domain.buckets.event import BucketEvent
    from ...domain.transactions.models import Transaction
    from .models import LedgerRemovalBlocker

_ROW_REFUSALS = (
    TransactionValidationError,
    TransactionNotFoundError,
    InvoiceLinkError,
    LedgerWriteRefusedBeforeWriteError,
)
"""What the single actions raise before their one write, so the row stored nothing."""

_SOURCE_COMMANDS: dict[LedgerRowBatchOperationId, str] = {
    LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID: "aeat app ledger exclude",
    LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID: "aeat app ledger link",
    LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID: "aeat app ledger attach",
}

_RowApplier = Callable[[], tuple["Transaction", int]]
"""Run one row's single action; return the movement as stored after it and how many events it recorded."""


def _refused(
    transaction_id: str, cause: LedgerBatchRowCause, messages: tuple[str, ...] = ()
) -> LedgerRowBatchRowResult:
    return LedgerRowBatchRowResult(
        transaction_id=transaction_id,
        outcome="conflict" if cause in {"changed_since_seen", "not_found"} else "refused",
        cause=cause,
        messages=messages[:LEDGER_BATCH_UPDATE_MAX_ROW_MESSAGES],
    )


def _unchanged(current: Transaction) -> LedgerRowBatchRowResult:
    return LedgerRowBatchRowResult(
        transaction_id=current.transaction_id,
        outcome="unchanged",
        modified_at=current.modified_at.isoformat(),
    )


class LedgerRowBatchRun:
    """Run one batch's rows in order against the profile's ledger ports."""

    def __init__(
        self,
        *,
        operation_id: LedgerRowBatchOperationId,
        payload: LedgerRowBatchRequest,
        ports: LedgerActionPorts,
        actor: str,
    ) -> None:
        """Bind the batch's request, its exact-profile ports and the actor it records."""
        self.operation_id: LedgerRowBatchOperationId = operation_id
        self.payload = payload
        self.ports = ports
        self.actor = actor
        self.bucket_id = str(payload.profile_id)
        self.source_command = _SOURCE_COMMANDS[operation_id]
        self.results: list[LedgerRowBatchRowResult] = []
        self.written = 0
        """How many rows the run has stored so far."""
        self._staged: list[tuple[Transaction, Transaction, BucketEvent]] = []
        self._exclusion_blockers: Mapping[str, tuple[LedgerRemovalBlocker, ...]] = {}
        self._now = now()

    def run(self) -> tuple[LedgerRowBatchRowResult, ...]:
        """Answer every row in request order; one refusal never stops the others."""
        repository = resolve_transaction_repository(
            bucket_id=self.bucket_id, repository=self.ports.transaction_repository
        )
        rows = self.payload.rows
        if isinstance(self.payload, LedgerExcludeBatchRequest):
            self._prepare_exclusions(self.payload)
        opened = repository.load_by_ids(
            {row.transaction_id for row in rows}, operation=self.ports.operation
        ).transactions
        with (
            override_settings(cadrumo_output_language=self.payload.output_language.value),
            validating_governed_facts(self.ports.operation),
        ):
            for row in rows:
                self.results.append(self._row(row, opened.get(row.transaction_id)))
        self._write_staged()
        return tuple(self.results)

    def _prepare_exclusions(self, payload: LedgerExcludeBatchRequest) -> None:
        """Validate the batch's actor and reason once and read the finalized-filing guard once."""
        self.actor = require_actor(self.actor, operation="ledger review exclusion")
        require_recordable_reason(payload.reason, operation="ledger review exclusion")
        self.source_command = require_source_command(self.source_command, operation="ledger review exclusion")
        self._exclusion_blockers = blockers_by_source_transaction_id(
            bucket_id=self.bucket_id,
            work_unit_repository=self.ports.work_unit_repository,
            calculation_repository=self.ports.calculation_repository,
            operation=self.ports.operation,
        )

    def _write_staged(self) -> None:
        """Store every staged exclusion and its event as one unit guarded on the rows read."""
        if not self._staged:
            return
        replace_transactions_and_events(
            transaction_repository=resolve_transaction_repository(
                bucket_id=self.bucket_id, repository=self.ports.transaction_repository
            ),
            event_repository=resolve_bucket_event_repository(
                bucket_id=self.bucket_id, repository=self.ports.bucket_event_repository
            ),
            opened=tuple(current for current, _, _ in self._staged),
            written=tuple(replacement for _, replacement, _ in self._staged),
            events=tuple(event for _, _, event in self._staged),
            operation=self.ports.operation,
        )
        self.written += len(self._staged)
        self._staged.clear()

    def _row(
        self,
        row: LedgerExcludeBatchRow | LedgerLinkBatchRow | LedgerAttachBatchRow,
        current: Transaction | None,
    ) -> LedgerRowBatchRowResult:
        if current is None:
            return _refused(row.transaction_id, "not_found")
        if current.modified_at != row.expected_modified_instant():
            return _refused(row.transaction_id, "changed_since_seen")
        if not takes_changes(current.lifecycle_state):
            return _refused(row.transaction_id, "not_active")
        applier = self._applier(row, current)
        if applier is None:
            return _unchanged(current)
        try:
            stored, event_count = applier()
        except _ROW_REFUSALS as error:
            sentence = ledger_refusal_sentence(error, fallback=type(error).__name__)
            return _refused(row.transaction_id, batch_row_error_cause(error), (sentence,))
        if not event_count:
            return _unchanged(stored)
        if not isinstance(row, LedgerExcludeBatchRow):
            self.written += 1
        return LedgerRowBatchRowResult(
            transaction_id=row.transaction_id,
            outcome="applied",
            modified_at=stored.modified_at.isoformat(),
            bucket_event_count=event_count,
        )

    def _applier(
        self,
        row: LedgerExcludeBatchRow | LedgerLinkBatchRow | LedgerAttachBatchRow,
        current: Transaction,
    ) -> _RowApplier | None:
        """Return the single action for the row, or ``None`` when the row already holds what it asks."""
        if isinstance(row, LedgerExcludeBatchRow):
            if current.business_classification is BusinessClassification.REVIEWED_EXCLUDED:
                return None
            return lambda: self._exclude(current)
        if isinstance(row, LedgerLinkBatchRow):
            if current.invoice_id == row.invoice_id:
                return None
            return lambda: self._link(current, row.invoice_id)
        if isinstance(row, LedgerAttachBatchRow):
            evidence_held = row.purchase_invoice_evidence_id in (None, current.purchase_invoice_evidence_id)
            if evidence_held and set(row.attachment_ids) <= set(current.attachment_ids):
                return None
            return lambda: self._attach(current, row)
        assert_never(row)

    def _exclude(self, current: Transaction) -> tuple[Transaction, int]:
        """Stage the single exclusion's row and event; the batch stores every staged row at once."""
        payload = self.payload
        if not isinstance(payload, LedgerExcludeBatchRequest):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        blockers = tuple(
            blocker
            for source_id in transaction_modelo_source_ids(current)
            for blocker in self._exclusion_blockers.get(source_id, ())
        )
        replacement, event = reviewed_exclusion(
            current,
            bucket_id=self.bucket_id,
            actor=self.actor,
            reason=payload.reason,
            source_command=self.source_command,
            now=self._now,
            blockers=blockers,
        )
        self._staged.append((current, replacement, event))
        return replacement, 1

    def _link(self, current: Transaction, invoice_id: str) -> tuple[Transaction, int]:
        result = link_manual_transaction_invoice(
            bucket_id=self.bucket_id,
            transaction_id=current.transaction_id,
            invoice_id=invoice_id,
            actor=self.actor,
            source_command=self.source_command,
            ports=self.ports,
            operation=self.ports.operation,
        )
        stored = result.transactions.get(result.transaction_id)
        if stored is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        return stored, len(result.bucket_event_ids)

    def _attach(self, current: Transaction, row: LedgerAttachBatchRow) -> tuple[Transaction, int]:
        result = attach_manual_transaction_evidence(
            bucket_id=self.bucket_id,
            transaction_id=current.transaction_id,
            purchase_invoice_evidence_id=row.purchase_invoice_evidence_id,
            attachment_ids=row.attachment_ids,
            actor=self.actor,
            source_command=self.source_command,
            ports=self.ports,
            expected_current=current,
            operation=self.ports.operation,
        )
        return result.transaction, len(result.bucket_event_ids)


class _LedgerRowBatchExecutor:
    """Run one batch form under exact-profile commit custody."""

    _operation_id: LedgerRowBatchOperationId
    _request_type: type[LedgerExcludeBatchRequest] | type[LedgerLinkBatchRequest] | type[LedgerAttachBatchRequest]

    def __init__(
        self,
        ports_factory: LedgerActionPortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain the trusted exact-profile ledger composition."""
        self._ports_factory = ports_factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str:
        """Answer every row and publish the per-row result."""
        payload = request.payload
        if request.definition_id != self._operation_id or not isinstance(payload, self._request_type):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(self._operation_id)
        bucket_id = str(payload.profile_id)
        actor = execution_actor_label(
            self._execution_caller_reader, context, supplied=payload.actor or bucket_id or "operator"
        )
        operation: PinnedAuthorityOperation = context.authority_operation
        ports = await asyncio.to_thread(self._ports_factory, bucket_id=bucket_id, operation=operation)
        require_exact_ledger_action_ports(ports, bucket_id=bucket_id, operation=operation)
        run = LedgerRowBatchRun(operation_id=self._operation_id, payload=payload, ports=ports, actor=actor)

        async def commit() -> tuple[LedgerRowBatchRowResult, ...]:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    rows = await asyncio.to_thread(run.run)
                except BaseException:
                    # Rows answered before the failure stay written; the failing
                    # row's own write is unknown.
                    if run.written:
                        await context.events.effect(OperationEffect.PARTIAL)
                    raise
                await context.events.effect(OperationEffect.UPDATED if run.written else OperationEffect.NONE)
                return rows

        rows = await await_cancellation_complete(commit(), task_name=self._operation_id)
        result = LedgerRowBatchResult(
            profile_id=payload.profile_id,
            operation_id=self._operation_id,
            rows=rows,
            counts=row_batch_counts(rows),
        )
        return await context.operands.put(LedgerRowBatchExecutionResult(result=result), written_at=now())


class LedgerExcludeBatchExecutor(_LedgerRowBatchExecutor):
    """Execute ``ledger.exclude.batch``."""

    _operation_id = LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID
    _request_type = LedgerExcludeBatchRequest


class LedgerLinkBatchExecutor(_LedgerRowBatchExecutor):
    """Execute ``ledger.link.batch``."""

    _operation_id = LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID
    _request_type = LedgerLinkBatchRequest


class LedgerAttachBatchExecutor(_LedgerRowBatchExecutor):
    """Execute ``ledger.attach.batch``."""

    _operation_id = LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID
    _request_type = LedgerAttachBatchRequest


_EXECUTORS: dict[LedgerRowBatchOperationId, type[_LedgerRowBatchExecutor]] = {
    LEDGER_EXCLUDE_BATCH_OPERATION_DEFINITION_ID: LedgerExcludeBatchExecutor,
    LEDGER_LINK_BATCH_OPERATION_DEFINITION_ID: LedgerLinkBatchExecutor,
    LEDGER_ATTACH_BATCH_OPERATION_DEFINITION_ID: LedgerAttachBatchExecutor,
}


def project_ledger_row_batch_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release a batch result only with a success receipt whose effect matches its written rows."""
    if type(result) is not LedgerRowBatchExecutionResult:
        raise ValueError("invalid ledger batch result")
    projected = result.result
    if (
        receipt.identity.definition_id != projected.operation_id
        or receipt.identity.subject_ref != profile_operation_subject(str(projected.profile_id))
    ):
        raise ValueError("ledger batch result belongs to another operation or profile")
    effect = OperationEffect.UPDATED if projected.counts.applied else OperationEffect.NONE
    if (
        receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.diagnostic_ref is not None
        or receipt.effect is not effect
    ):
        raise ValueError("ledger batch success has an incompatible terminal receipt")
    return projected


def build_ledger_row_batch_definition(
    operation_id: LedgerRowBatchOperationId,
    ports_factory: LedgerActionPortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare one exact-profile batch form with its bounded per-row result."""
    executor_type = _EXECUTORS[operation_id]
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=operation_id,
        request_type=executor_type._request_type,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerRowBatchExecutionResult,
        executor_type=executor_type,
        build=lambda: executor_type(ports_factory, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
    )


def _access_resolver(
    operation_id: LedgerRowBatchOperationId,
) -> Callable[[OperationRequest[BaseModel], OperationAccessContext], ResolvedOperationAccess]:
    request_type = _EXECUTORS[operation_id]._request_type

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        return resolve_ledger_request_commit_access(
            request, context, definition_id=operation_id, request_type=request_type
        )

    return resolve


def build_ledger_row_batch_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Enroll one batch form's exact request, per-row result and commit access."""
    operation_id = definition.definition_id
    if operation_id not in _EXECUTORS:
        raise ValueError(f"not a ledger batch form: {operation_id}")
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerRowBatchResult,
        result_projector=project_ledger_row_batch_result,
        access_resolver=_access_resolver(operation_id),
    )


__all__ = [
    "LedgerAttachBatchExecutor",
    "LedgerExcludeBatchExecutor",
    "LedgerLinkBatchExecutor",
    "LedgerRowBatchRun",
    "build_ledger_row_batch_definition",
    "build_ledger_row_batch_registration",
    "project_ledger_row_batch_result",
]
