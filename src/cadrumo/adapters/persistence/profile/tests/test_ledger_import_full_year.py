"""A full year's bank statement imports whole through the registered import operation.

Every case runs the registered executor over the real CSV provider, the real
encrypted transaction catalogue and the real bucket-event history of one
isolated profile. The statement is synthetic and larger than the earlier
4,096-row import bound.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import Connection

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.persistence.storage.sql.secure_object_writes import SecureObjectWriteOperations
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.actions_import import LedgerProviderID
from cadrumo.application.ledger.import_operation import (
    LEDGER_IMPORT_OPERATION_DEFINITION_ID,
    MAX_LEDGER_IMPORT_LISTED_ROWS,
    MAX_LEDGER_IMPORT_ROWS,
    LedgerImportExecutionResult,
    LedgerImportExecutor,
    LedgerImportOperationPorts,
    LedgerImportRequest,
    LedgerImportResultProjection,
    project_ledger_import_result,
)
from cadrumo.application.ledger.list_query import LedgerTransactionListQuery, query_ledger_transaction_list
from cadrumo.application.ledger.persistence_ports import LedgerPersistenceConflictError
from cadrumo.application.operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from cadrumo.application.operations.page_contract import PageSortKey
from cadrumo.application.operations.refusal_evidence import OperationRefusalEvidence
from cadrumo.application.review.filter import LedgerReviewFilterSpec
from cadrumo.application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.domain.transactions.import_fingerprints import StoredImportKeys
from cadrumo.domain.transactions.ledger_walk import every_transaction
from cadrumo.domain.transactions.own_accounts import OwnAccountRegister

from ..buckets import BucketEventHistoryRepository
from ..transactions import TransactionCatalogueRepository
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PROFILE = UUID("26262626-2626-4626-8626-262626262626")
_YEAR_ROWS = 6_100
"""About a busy account's year of movements, more than the earlier 4,096-row bound."""


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """One isolated encrypted profile store per case."""
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=str(_PROFILE)) as profile:
        yield profile.repository


@pytest.fixture
def operation(monkeypatch: pytest.MonkeyPatch) -> Iterator[PinnedAuthorityOperation]:
    """Run each import inside one pinned authority operation for the one active profile."""
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    with bundled_indexed_authority().operation() as operation:
        yield operation


class _NoOwnAccounts:
    """A profile with no registered own account; the import never writes the register."""

    def load(self) -> OwnAccountRegister:
        return OwnAccountRegister()

    def mutate(self, change: Callable[[OwnAccountRegister], OwnAccountRegister]) -> OwnAccountRegister:
        raise AssertionError("ledger import never writes the own-account register")


def _statement(path: Path, *, rows: int, invalid_rows: tuple[int, ...] = ()) -> Path:
    """Write a synthetic statement of ``rows`` movements spread over one supported year."""
    first_day = date(filing_year_envelope().horizon, 1, 1)
    lines = ["Fecha,Concepto,Importe"]
    for index in range(rows):
        booked = first_day + timedelta(days=index % 365)
        sign = "-" if index % 3 else ""
        lines.append(f"{booked:%d/%m/%Y},Movimiento sintetico {index},{sign}{10 + index % 97}.{index % 100:02d}")
    for position in invalid_rows:
        lines.insert(position, "no es una fecha,Fila rota,importe")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _import(
    secure_objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    statement: Path,
    *,
    effects: list[OperationEffect] | None = None,
    dry_run: bool = False,
) -> LedgerImportResultProjection:
    """Run one import to its settled projection, as the operation host would.

    An import that read nothing settles refused, its result kept as the refusal's detail.
    """
    stored = RecordingOperands("e" * 64)
    recorded = RecordingEvents()

    def ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerImportOperationPorts:
        assert bucket_id == str(_PROFILE)
        return LedgerImportOperationPorts(
            import_ports=build_ledger_import_ports(),
            transaction_repository=TransactionCatalogueRepository(bucket_id=bucket_id, objects=secure_objects),
            bucket_event_repository=BucketEventHistoryRepository(objects=secure_objects),
            currency_normalizer=CurrencyNormalizationService(),
            operation=operation,
            own_accounts=_NoOwnAccounts(),
        )

    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=recorded,
        operands=stored,
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerImportRequest(
            profile_id=_PROFILE, files=(statement,), provider=LedgerProviderID.CSV, dry_run=dry_run
        ),
    )
    try:
        outcome = asyncio.run(LedgerImportExecutor(ports).execute(request, context))
    finally:
        if effects is not None:
            effects.extend(recorded.effects)
    execution = stored.stored[0]
    assert isinstance(execution, LedgerImportExecutionResult)
    refused = isinstance(outcome, OperationRefusalEvidence)
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=1,
        condition=OperationTerminalCondition.REFUSED if refused else OperationTerminalCondition.SUCCEEDED,
        effect=recorded.effects[-1],
        settled_at=datetime(filing_year_envelope().horizon, 12, 31, 12, 0, tzinfo=UTC),
        result_ref=None if refused else "e" * 64,
        refusal_ref=outcome.refusal_code if refused else None,
        refusal_detail_ref=outcome.detail_ref if refused else None,
    )
    return project_ledger_import_result(execution, receipt)


def _stored_rows(secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> int:
    return len(
        every_transaction(
            TransactionCatalogueRepository(bucket_id=str(_PROFILE), objects=secure_objects), operation=operation
        ).transactions
    )


def _paged_import_rows(
    secure_objects: SecureObjectRepository, import_batch_id: str, *, operation: PinnedAuthorityOperation
) -> tuple[int, set[str]]:
    """Read one import's rows of the statement's year page by page, as a window reads more than an answer lists."""
    spec = LedgerReviewFilterSpec.from_strings(
        (f"import={import_batch_id}", "period=0A", f"year={filing_year_envelope().horizon}")
    )
    seen: set[str] = set()
    after: PageSortKey | None = None
    total = 0
    transactions = TransactionCatalogueRepository(bucket_id=str(_PROFILE), objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)
    # The keyed routes a listing kept by import reads are those of the store's adopted row layout.
    secure_objects.adopt_row_layout()
    events.adopt_stored_layout()
    transactions.adopt_stored_layout(operation=operation)
    with ledger_ports_for_test(
        bucket_id=str(_PROFILE),
        objects=secure_objects,
        transaction_repository=transactions,
        bucket_event_repository=events,
    ) as ports:
        while True:
            page = query_ledger_transaction_list(
                LedgerTransactionListQuery(spec=spec, limit=1_000, after=after),
                bucket_id=str(_PROFILE),
                ports=ports,
                operation=operation,
            )
            total = page.total
            seen.update(result.transaction.transaction_id for result in page.results)
            if page.next_after is None:
                return total, seen
            after = page.next_after


def _import_events(secure_objects: SecureObjectRepository) -> list[tuple[str, str]]:
    """Each stored import event's transaction and import record."""
    history = BucketEventHistoryRepository(objects=secure_objects).load().for_bucket(str(_PROFILE))
    return [
        (event.object_id, event.payload["import_batch_id"])
        for event in history
        if event.event_type is BucketEventType.LEDGER_TRANSACTION_IMPORTED
    ]


def test_a_full_year_statement_imports_every_row_once_and_a_retry_imports_nothing(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    assert _YEAR_ROWS > 4_096
    assert MAX_LEDGER_IMPORT_ROWS >= _YEAR_ROWS
    statement = _statement(tmp_path / "year.csv", rows=_YEAR_ROWS)

    first = _import(secure_objects, operation, statement)

    assert first.refused_files == ()
    assert (first.rows, first.imported, first.skipped) == (_YEAR_ROWS, _YEAR_ROWS, 0)
    assert len(first.imported_transaction_refs) == MAX_LEDGER_IMPORT_LISTED_ROWS
    assert _stored_rows(secure_objects, operation=operation) == _YEAR_ROWS
    events = _import_events(secure_objects)
    assert len({transaction_id for transaction_id, _ in events}) == len(events) == _YEAR_ROWS
    # One import record: every row's event names the same import.
    assert {record for _, record in events} == {first.import_batch_id}

    retry_effects: list[OperationEffect] = []
    retry = _import(secure_objects, operation, statement, effects=retry_effects)

    assert (retry.rows, retry.imported, retry.skipped) == (_YEAR_ROWS, 0, _YEAR_ROWS)
    assert retry_effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]
    assert _stored_rows(secure_objects, operation=operation) == _YEAR_ROWS
    assert len(_import_events(secure_objects)) == _YEAR_ROWS

    # The answer names the first rows; every imported row pages through the ledger list by its import.
    assert first.import_batch_id is not None
    total, paged = _paged_import_rows(secure_objects, first.import_batch_id, operation=operation)
    assert (total, len(paged)) == (_YEAR_ROWS, _YEAR_ROWS)
    assert {ref.transaction_id for ref in first.imported_transaction_refs} <= paged


def test_a_failure_inside_the_commit_leaves_nothing_and_a_retry_imports_every_row_once(
    secure_objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows of one statement commit in one transaction: a fault after some rows hit the
    database rolls all of them back, the operation stays UNKNOWN, and a retry completes it."""
    statement = _statement(tmp_path / "year.csv", rows=_YEAR_ROWS)
    real_insert = SecureObjectWriteOperations._execute_insert_rows
    inserted: list[int] = []

    def insert_then_fail(
        self: SecureObjectWriteOperations, session: Connection, rows: Sequence[dict[str, object]]
    ) -> None:
        real_insert(self, session, rows)
        inserted.append(len(rows))
        if len(rows) >= _YEAR_ROWS:
            raise OSError("injected fault after the statement's rows were written")

    monkeypatch.setattr(SecureObjectWriteOperations, "_execute_insert_rows", insert_then_fail)
    failed_effects: list[OperationEffect] = []
    with pytest.raises(OSError, match="injected fault"):
        _import(secure_objects, operation, statement, effects=failed_effects)
    monkeypatch.undo()

    assert inserted and max(inserted) >= _YEAR_ROWS
    # The operation never claims an outcome it cannot prove: it stays UNKNOWN.
    assert failed_effects == [OperationEffect.UNKNOWN]
    assert _stored_rows(secure_objects, operation=operation) == 0
    assert _import_events(secure_objects) == []

    retry = _import(secure_objects, operation, statement)

    assert (retry.rows, retry.imported, retry.skipped) == (_YEAR_ROWS, _YEAR_ROWS, 0)
    assert _stored_rows(secure_objects, operation=operation) == _YEAR_ROWS
    assert len(_import_events(secure_objects)) == _YEAR_ROWS


def test_a_dry_run_of_a_full_year_reports_every_row_and_writes_nothing(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    preview = _import(secure_objects, operation, _statement(tmp_path / "year.csv", rows=_YEAR_ROWS), dry_run=True)

    assert (preview.rows, preview.imported, preview.refused_files) == (_YEAR_ROWS, _YEAR_ROWS, ())
    assert sum(len(item.rows) for item in preview.preview_files) == MAX_LEDGER_IMPORT_LISTED_ROWS
    assert _stored_rows(secure_objects, operation=operation) == 0


def test_a_dry_run_of_a_full_year_with_broken_rows_counts_and_names_them(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    statement = _statement(tmp_path / "year.csv", rows=_YEAR_ROWS, invalid_rows=(10, 3_000, 6_000))

    preview = _import(secure_objects, operation, statement, dry_run=True)

    (refusal,) = preview.refused_files
    assert refusal.reason_code == "invalid_rows"
    assert (refusal.invalid_row_count, refusal.valid_row_count) == (3, _YEAR_ROWS)
    assert len({finding.row for finding in refusal.row_findings}) == 3
    assert _stored_rows(secure_objects, operation=operation) == 0


def test_a_row_stored_while_the_import_ran_refuses_the_import_and_survives(
    secure_objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A movement another writer stores after the import read its keys refuses the whole batch.

    The other writer imports the first movement from another file, so its row
    has another id; the insert refuses the batch by the movement's import
    fingerprint, read in the transaction that would add the rows.
    """
    statement = _statement(tmp_path / "year.csv", rows=5)
    first_movement = _statement(tmp_path / "first.csv", rows=1)
    real_keys = TransactionCatalogueRepository.stored_import_keys
    interleaved: list[bool] = []

    def keys_then_another_writer(
        self: TransactionCatalogueRepository,
        transaction_ids: Collection[str],
        fingerprints: Collection[str],
        day_keys: Collection[str],
        *,
        operation: PinnedAuthorityOperation,
    ) -> StoredImportKeys:
        keys = real_keys(self, transaction_ids, fingerprints, day_keys, operation=operation)
        if not interleaved:
            interleaved.append(True)
            assert _import(secure_objects, operation, first_movement).imported == 1
        return keys

    monkeypatch.setattr(TransactionCatalogueRepository, "stored_import_keys", keys_then_another_writer)
    effects: list[OperationEffect] = []
    with pytest.raises(LedgerPersistenceConflictError):
        _import(secure_objects, operation, statement, effects=effects)
    monkeypatch.undo()

    assert effects == [OperationEffect.UNKNOWN]
    assert _stored_rows(secure_objects, operation=operation) == 1
    retry = _import(secure_objects, operation, statement)
    assert (retry.imported, retry.skipped) == (4, 1)
    assert _stored_rows(secure_objects, operation=operation) == 5
