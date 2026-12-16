"""A movement's history serves one page at a time, newest recorded first.

A page reads only the events of the movement it names, found by key; the
pages together hold every event once while others are recorded, and a cursor
continues only the chain, operation and profile it was served for.

Real behaviour throughout: an isolated encrypted profile, the production
writers and stores, and the registered history executors.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from ...adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ...adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ...application.ledger.history_operation import (
    LEDGER_HISTORY_OPERATION_DEFINITION_ID,
    LEDGER_HISTORY_TYPED_OPERATION_DEFINITION_ID,
    LedgerHistoryExecutor,
    LedgerHistoryProjection,
    LedgerHistoryRequest,
    LedgerHistoryTypedExecutor,
    LedgerHistoryTypedProjection,
)
from ...application.ledger.models import ManualLedgerTransactionCommand
from ...application.ledger.tests.manual_transaction_support import create_manual_transaction
from ...application.operations.models import OperationRequest
from ...application.operations.page_contract import PAGE_LIMIT_DEFAULT, PageCursorRefusedError, encode_page_cursor
from ...application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ...core.operations import profile_operation_subject
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import build_bucket_event
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.transactions.enums import TransactionDirection
from ..ledger_action_composition import compose_ledger_action_ports, compose_ledger_read_ports

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("19019019-0190-4190-8190-190190190190")
_BUCKET = str(_PROFILE)
_AT = datetime(filing_year_envelope().horizon, 3, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def movement(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> Generator[str]:
    """One stored movement, with its creation event, in an adopted history."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET):
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=date(filing_year_envelope().horizon, 2, 10),
                amount=Decimal("60.50"),
                direction=TransactionDirection.OUTGOING,
                counterparty="Proveedor Sintetico SL",
                description="factura de telefono",
                actor="ledger-history-pages",
            ),
            ports=compose_ledger_action_ports(bucket_id=_BUCKET, operation=authority_operation),
            occurred_at=_AT,
            operation=authority_operation,
        )
        adopt_event_history(_BUCKET)
        yield created.ref.transaction_id


def _classified(transaction_id: str, minutes: int) -> BucketEvent:
    return build_bucket_event(
        bucket_id=_BUCKET,
        event_type=BucketEventType.LEDGER_TRANSACTION_CLASSIFIED,
        occurred_at=_AT + timedelta(minutes=minutes),
        actor="ledger-history-pages",
        object_type=BucketEventObjectType.LEDGER_TRANSACTION,
        object_id=transaction_id,
        payload={"classification": "BUSINESS", "step": str(minutes)},
        payload_version=1,
    )


def _record(*events: BucketEvent) -> None:
    BucketEventHistoryRepository(objects=secure_object_repository_for_bucket(_BUCKET)).append_events(events)


def _read(
    payload: LedgerHistoryRequest, operation: PinnedAuthorityOperation, *, typed: bool = False
) -> LedgerHistoryProjection | LedgerHistoryTypedProjection:
    definition_id = LEDGER_HISTORY_TYPED_OPERATION_DEFINITION_ID if typed else LEDGER_HISTORY_OPERATION_DEFINITION_ID
    executor = (LedgerHistoryTypedExecutor if typed else LedgerHistoryExecutor)(compose_ledger_read_ports)
    operands = RecordingOperands("0" * 64)
    asyncio.run(
        executor.execute(
            OperationRequest[LedgerHistoryRequest](
                definition_id=definition_id, subject_ref=profile_operation_subject(_BUCKET), payload=payload
            ),
            executor_context(
                definition_id,
                profile_id=_BUCKET,
                operation=operation,
                cancellation=IrreversibleSectionGrant(),
                events=RecordingEvents(),
                operands=operands,
            ),
        )
    )
    (stored,) = operands.stored
    assert isinstance(stored, LedgerHistoryTypedProjection if typed else LedgerHistoryProjection)
    return stored


def _request(transaction_id: str, **page: object) -> LedgerHistoryRequest:
    return LedgerHistoryRequest.model_validate(
        {"profile_id": _PROFILE, "transaction_prefix": transaction_id[:12], **page}
    )


def test_the_pages_serve_every_event_once_newest_first_while_others_are_recorded(
    movement: str, authority_operation: PinnedAuthorityOperation
) -> None:
    for typed in (False, True):
        whole = _read(_request(movement), authority_operation, typed=typed)
        assert whole.next_cursor is None
        created = [event.event_id for event in whole.items]
        steps = tuple(_classified(movement, minutes) for minutes in range(1 + 10 * typed, 8 + 10 * typed))
        _record(*steps[:4])
        _record(*steps[4:])

        served: list[str] = []
        page = _read(_request(movement, limit=3), authority_operation, typed=typed)
        late = _classified(movement, 100 + typed)
        _record(late)
        served.extend(event.event_id for event in page.items)
        while page.next_cursor is not None:
            page = _read(_request(movement, limit=3, cursor=page.next_cursor), authority_operation, typed=typed)
            assert len(page.items) <= 3
            served.extend(event.event_id for event in page.items)

        assert served[: len(steps)] == [event.event_id for event in reversed(steps)]
        assert served[len(steps) :][-len(created) :] == created
        assert late.event_id not in served
        assert _read(_request(movement, limit=1), authority_operation, typed=typed).items[0].event_id == late.event_id


def test_the_default_page_holds_fifty_events_and_a_cursor_for_the_rest(
    movement: str, authority_operation: PinnedAuthorityOperation
) -> None:
    _record(*(_classified(movement, minutes) for minutes in range(1, 61)))

    first = _read(_request(movement), authority_operation)
    rest = _read(_request(movement, limit=500, cursor=first.next_cursor), authority_operation)

    assert len(first.items) == PAGE_LIMIT_DEFAULT
    assert first.next_cursor is not None
    assert rest.next_cursor is None
    assert len({event.event_id for event in (*first.items, *rest.items)}) == len(first.items) + len(rest.items)


def test_a_cursor_continues_only_its_own_chain_operation_and_profile(
    movement: str, authority_operation: PinnedAuthorityOperation
) -> None:
    _record(*(_classified(movement, minutes) for minutes in range(1, 4)))
    cursor = _read(_request(movement, limit=1), authority_operation).next_cursor
    assert cursor is not None

    refused = (
        cursor[:-1] + ("0" if cursor[-1] != "0" else "1"),
        _read(_request(movement, limit=1), authority_operation, typed=True).next_cursor,
        encode_page_cursor((movement, 0, 1), operation=LEDGER_HISTORY_OPERATION_DEFINITION_ID, profile_id=UUID(int=1)),
        encode_page_cursor(("f" * 64, 0, 1), operation=LEDGER_HISTORY_OPERATION_DEFINITION_ID, profile_id=_PROFILE),
        encode_page_cursor((movement, 1, 1), operation=LEDGER_HISTORY_OPERATION_DEFINITION_ID, profile_id=_PROFILE),
    )
    for foreign in refused:
        assert foreign is not None
        with pytest.raises(PageCursorRefusedError):
            _read(_request(movement, limit=1, cursor=foreign), authority_operation)
