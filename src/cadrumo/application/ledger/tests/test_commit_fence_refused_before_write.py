"""The commit fence keeps a write-boundary refusal apart from an uncertain write.

A refusal the repository raised before storing any byte is a known no-write: it
publishes no ``UNKNOWN`` as the settled effect and leaves no uncertain write. Any
other writer failure stays uncertain, because it may have stored something.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast

import pytest

from ....core.operations import OperationEffect
from ....domain.transactions.errors import TransactionValidationError
from ...operations.owner import OperationExecutorContext
from ..commit_fence import (
    LedgerCommitAttemptTracker,
    is_guaranteed_prewrite_failure,
    is_refused_before_any_write,
    run_with_ledger_commit_fence,
)
from ..persistence_ports import LedgerWriteRefusedBeforeWriteError
from .recording_executor_context_support import RecordingEvents

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


class _Cancellation:
    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        yield


def _run(tracker: LedgerCommitAttemptTracker, writes: list[Callable[[], None]]) -> RecordingEvents:
    events = RecordingEvents()
    context = cast(OperationExecutorContext, SimpleNamespace(cancellation=_Cancellation(), events=events))

    def work() -> None:
        for write in writes:
            tracker.call_writer(write)

    asyncio.run(run_with_ledger_commit_fence(work, tracker=tracker, context=context, task_name="fence-test"))
    return events


def _refused() -> None:
    raise LedgerWriteRefusedBeforeWriteError(
        TransactionValidationError("a cash-accounting row requires operation_date")
    )


def _written() -> None:
    return None


def test_a_refusal_before_write_is_re_raised_and_leaves_no_uncertain_write() -> None:
    tracker = LedgerCommitAttemptTracker()

    with pytest.raises(LedgerWriteRefusedBeforeWriteError) as refused:
        _run(tracker, [_refused])

    assert refused.value.fault == "ERROR_TRANSACTION_VALIDATION"
    assert tracker.has_uncertain_write is False
    assert tracker.has_possible_write is False
    assert tracker.effect(incomplete=False) is OperationEffect.NONE
    assert is_refused_before_any_write(tracker) is True
    assert is_guaranteed_prewrite_failure(tracker) is False


def test_the_fence_publishes_no_effect_after_the_refused_call() -> None:
    tracker = LedgerCommitAttemptTracker()
    events = RecordingEvents()
    context = cast(OperationExecutorContext, SimpleNamespace(cancellation=_Cancellation(), events=events))

    with pytest.raises(LedgerWriteRefusedBeforeWriteError):
        asyncio.run(
            run_with_ledger_commit_fence(
                lambda: tracker.call_writer(_refused), tracker=tracker, context=context, task_name="fence-test"
            )
        )

    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.NONE]


def test_a_refusal_after_a_confirmed_write_reports_the_earlier_write() -> None:
    tracker = LedgerCommitAttemptTracker()

    with pytest.raises(LedgerWriteRefusedBeforeWriteError):
        _run(tracker, [_written, _refused])

    assert tracker.has_uncertain_write is False
    assert tracker.confirmed_write is True
    assert is_refused_before_any_write(tracker) is False
    assert tracker.effect(incomplete=True) is OperationEffect.PARTIAL


def test_any_other_writer_failure_stays_an_uncertain_write() -> None:
    tracker = LedgerCommitAttemptTracker()

    def failed() -> None:
        raise RuntimeError("storage stopped mid-write")

    with pytest.raises(RuntimeError):
        _run(tracker, [failed])

    assert tracker.has_uncertain_write is True
    assert tracker.refused_before_write is False
    assert is_refused_before_any_write(tracker) is False
    assert tracker.effect(incomplete=False) is OperationEffect.UNKNOWN
