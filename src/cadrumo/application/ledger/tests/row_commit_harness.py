"""Executor harness for operations that resolve by the id index and commit the rows they read."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast, override
from uuid import UUID

from pydantic import BaseModel

from ....core.operations import OperationEffect, profile_operation_subject
from ....core.secure_object_write import SecureObjectWrite
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...operations.owner import OperationExecutorContext
from ..action_ports import LedgerActionPorts
from ..protocols import TransactionRowWriterProtocol


class _Events:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []

    async def phase(self, _phase: str) -> None:
        return None

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)


class _Operands:
    def __init__(self, result_ref: str) -> None:
        self.value: BaseModel | None = None
        self._result_ref = result_ref

    async def put(self, operand: BaseModel, *, written_at: object) -> str:
        self.value = operand
        return self._result_ref


class RowCommitHarness:
    """Ports, context and recorders for an executor that must read and write named rows only.

    Every whole-catalogue read and write refuses, so a pass proves the executor
    resolved its handles through the id index inside its irreversible section
    and handed the action the row-writing repository itself.
    """

    def __init__(self, *, profile_id: UUID, catalogue: TransactionCatalogue, verb: str, result_ref: str) -> None:
        self.in_commit = False
        self.prefix_reads: list[str] = []
        self.keyed_reads: list[tuple[str, ...]] = []
        self.catalogue = catalogue
        self.events = _Events()
        self.operands = _Operands(result_ref)
        self._profile_id = profile_id
        self.authority = cast(PinnedAuthorityOperation, object())
        self.repository = self._build_repository(profile_id, verb)
        self.ports = LedgerActionPorts(
            operation=self.authority,
            transaction_repository=cast(Any, self.repository),
            bucket_event_repository=cast(Any, object()),
            invoice_repository=cast(Any, SimpleNamespace(bucket_id=str(profile_id))),
            attachment_store=cast(Any, object()),
            usage_ratio_profile=cast(Any, object()),
            usage_ratio_profile_loader=cast(Any, object()),
            work_unit_repository=cast(Any, SimpleNamespace(bucket_id=str(profile_id))),
            calculation_repository=cast(Any, SimpleNamespace(bucket_id=str(profile_id))),
            purchase_invoice_evidence_records=(),
        )

    def _build_repository(self, profile_id: UUID, verb: str) -> object:
        harness = self
        catalogue = self.catalogue
        whole = f"{verb} must not read or write the whole ledger"
        by_rows = f"{verb} commits through its guarded row write"

        class TransactionRepository(InMemoryLedgerReads):
            bucket_id = str(profile_id)

            def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
                return True

            @override
            def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
                return catalogue

            @override
            def transaction_ids_with_prefix(
                self, prefix: str, *, operation: PinnedAuthorityOperation
            ) -> tuple[str, ...]:
                assert harness.in_commit
                harness.prefix_reads.append(prefix)
                return super().transaction_ids_with_prefix(prefix, operation=operation)

            def load_by_ids(
                self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
            ) -> TransactionCatalogue:
                assert harness.in_commit
                named = tuple(sorted(transaction_ids))
                harness.keyed_reads.append(named)
                return catalogue_from_loaded_transactions(
                    row for row in catalogue.transactions.values() if row.transaction_id in named
                )

            def save(self, _catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
                raise AssertionError(whole)

            def save_with_secure_object_writes(
                self,
                _catalogue: TransactionCatalogue,
                _extra_writes: tuple[SecureObjectWrite, ...],
                *,
                operation: PinnedAuthorityOperation,
            ) -> None:
                raise AssertionError(whole)

            def replace_if_current_with_secure_object_writes(
                self,
                _current: Transaction,
                _replacement: Transaction,
                _extra_writes: tuple[SecureObjectWrite, ...],
                *,
                operation: PinnedAuthorityOperation,
            ) -> None:
                raise AssertionError(by_rows)

            def replace_link_if_current_with_secure_object_writes(
                self,
                _current: Transaction,
                _replacement: Transaction,
                _extra_writes: tuple[SecureObjectWrite, ...],
                *,
                operation: PinnedAuthorityOperation,
            ) -> None:
                raise AssertionError(by_rows)

            def replace_rows_if_current_with_secure_object_writes(
                self,
                _opened: Sequence[Transaction],
                _written: Sequence[Transaction],
                _extra_writes: tuple[SecureObjectWrite, ...],
                *,
                operation: PinnedAuthorityOperation,
            ) -> None:
                raise AssertionError("the canonical action is replaced in these tests")

            def remove_if_current_with_secure_object_writes(
                self,
                _current: Transaction,
                _extra_writes: tuple[SecureObjectWrite, ...],
                *,
                operation: PinnedAuthorityOperation,
            ) -> None:
                raise AssertionError(by_rows)

        return TransactionRepository()

    def require_row_writer(self, ports: LedgerActionPorts) -> None:
        """Assert the action runs in the commit section with the row-writing repository itself."""
        assert self.in_commit
        assert ports.transaction_repository is self.repository
        assert isinstance(ports.transaction_repository, TransactionRowWriterProtocol)

    def context(self, definition_id: str) -> OperationExecutorContext:
        """Return an executor context whose irreversible section marks the commit window."""
        harness = self

        class Cancellation:
            @asynccontextmanager
            async def irreversible_section(self):
                harness.in_commit = True
                try:
                    yield
                finally:
                    harness.in_commit = False

        return cast(
            OperationExecutorContext,
            SimpleNamespace(
                identity=SimpleNamespace(
                    definition_id=definition_id,
                    subject_ref=profile_operation_subject(str(self._profile_id)),
                ),
                authority_operation=self.authority,
                cancellation=Cancellation(),
                events=self.events,
                operands=self.operands,
            ),
        )
