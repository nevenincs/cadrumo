"""A profile worker freezes its warm heap after composing ahead of a person and releases it with the session.

The composition is a stand-in held until each case releases it; the freeze, its
epochs and the host's admission and shutdown are real. The collector's permanent generation is process wide, so
each case restores the test session's own freeze afterwards.
"""

from __future__ import annotations

import gc
import threading
import weakref
from collections.abc import Generator
from datetime import timedelta
from typing import cast, override

import pytest

from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody
from cadrumo.application.operations.composition import OperationComposedServices
from cadrumo.application.operations.drain import OperationDrainResult

from ...adapters.worker_authorization_client import WorkerAuthorizationClient
from ..operation_host import ProfileWorkerOperationHost
from ..warm_heap import WarmHeapFreeze

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


@pytest.fixture(autouse=True)
def unfrozen_collector() -> Generator[None]:
    gc.unfreeze()
    try:
        yield
    finally:
        gc.collect()
        gc.freeze()


class _ComposingHost(ProfileWorkerOperationHost):
    """Compose a stand-in for the services, held until the case releases it."""

    def __init__(self, warm_heap: WarmHeapFreeze | None) -> None:
        # Neither is read: composition bookkeeping and shutdown never touch custody or the runtime.
        super().__init__(
            cast(ProfileWorkerCustody, object()),
            authorization=cast(WorkerAuthorizationClient, object()),
            warm_heap=warm_heap,
        )
        self.unblock = threading.Event()
        self.compositions = 0

    @override
    def _compose(self) -> OperationComposedServices:
        self.compositions += 1
        self.unblock.wait(timeout=30)
        return cast(OperationComposedServices, _Services())


class _Services:
    async def drain(self, _timeout: timedelta) -> OperationDrainResult:
        return OperationDrainResult(unresolved=(), recovery_required=())

    def end_session_reads(self) -> None:
        return None

    def adopt_profile_store(self) -> None:
        return None


class _Node:
    """A weakly referenceable object that can sit in a reference cycle."""

    def __init__(self) -> None:
        self.peer: object = self


def _collector_traverses(target: object) -> bool:
    """Whether the cyclic collector still lists ``target``; a frozen object is not listed.

    The freeze count is the live size of the permanent generation, so frozen
    objects another thread frees lower it at any moment; membership is exact.
    """
    return any(candidate is target for candidate in gc.get_objects())


def test_a_freeze_collects_first_and_a_release_returns_every_object() -> None:
    warm_heap = WarmHeapFreeze()
    cycle = _Node()
    garbage = weakref.ref(cycle)
    del cycle
    survivor: list[object] = []
    epoch = warm_heap.epoch
    warm_heap.freeze(epoch)
    assert warm_heap.frozen and gc.get_freeze_count() > 0
    assert garbage() is None
    assert not _collector_traverses(survivor)
    later: list[object] = []
    warm_heap.freeze(epoch)
    assert _collector_traverses(later)
    warm_heap.release()
    assert not warm_heap.frozen and gc.get_freeze_count() == 0
    assert _collector_traverses(survivor)
    warm_heap.release()
    assert gc.get_freeze_count() == 0


def test_a_freeze_for_an_ended_epoch_freezes_nothing() -> None:
    warm_heap = WarmHeapFreeze()
    admitted = warm_heap.epoch
    warm_heap.release()
    warm_heap.freeze(admitted)
    assert not warm_heap.frozen and gc.get_freeze_count() == 0
    warm_heap.freeze(warm_heap.epoch)
    assert warm_heap.frozen
    warm_heap.release()


@pytest.mark.asyncio
async def test_the_composition_ahead_freezes_the_heap_until_the_session_ends_and_each_admission_freezes_again() -> None:
    warm_heap = WarmHeapFreeze()
    host = _ComposingHost(warm_heap)
    host.unblock.set()

    host.start_composition_ahead()
    first = host._composition_ahead
    assert first is not None
    await first
    assert warm_heap.frozen and gc.get_freeze_count() > 0

    host.end_session_reads()
    assert not warm_heap.frozen and gc.get_freeze_count() == 0

    host.start_composition_ahead()
    second = host._composition_ahead
    assert second is not None and second is not first
    await second
    assert warm_heap.frozen
    assert host.compositions == 1

    result = await host.close()
    assert not result.needs_containment
    assert not warm_heap.frozen and gc.get_freeze_count() == 0


@pytest.mark.asyncio
async def test_a_session_ended_during_the_composition_leaves_nothing_frozen_after_it() -> None:
    warm_heap = WarmHeapFreeze()
    host = _ComposingHost(warm_heap)

    host.start_composition_ahead()
    ahead = host._composition_ahead
    assert ahead is not None and not ahead.done()
    host.end_session_reads()
    host.unblock.set()
    await ahead
    assert not warm_heap.frozen and gc.get_freeze_count() == 0

    await host.close()


@pytest.mark.asyncio
async def test_without_a_freeze_owner_nothing_is_frozen_and_the_composition_runs_once() -> None:
    host = _ComposingHost(None)
    host.unblock.set()

    host.start_composition_ahead()
    ahead = host._composition_ahead
    assert ahead is not None
    await ahead
    host.start_composition_ahead()
    assert host._composition_ahead is ahead
    assert gc.get_freeze_count() == 0
    assert host.compositions == 1

    await host.close()


def test_a_public_freeze_before_any_session_leaves_the_session_freeze_only_what_came_after() -> None:
    warm_heap = WarmHeapFreeze()
    public: list[object] = []
    cycle = _Node()
    garbage = weakref.ref(cycle)
    del cycle

    warm_heap.freeze_public()
    assert warm_heap.frozen and garbage() is None
    assert not _collector_traverses(public)

    session: list[object] = []
    assert _collector_traverses(session)
    warm_heap.freeze(warm_heap.epoch)
    assert not _collector_traverses(session)

    warm_heap.release()
    assert not warm_heap.frozen and gc.get_freeze_count() == 0
    assert _collector_traverses(public) and _collector_traverses(session)


def test_a_public_freeze_after_a_session_froze_the_heap_does_nothing() -> None:
    warm_heap = WarmHeapFreeze()
    warm_heap.freeze(warm_heap.epoch)
    later: list[object] = []
    warm_heap.freeze_public()
    assert _collector_traverses(later)
    warm_heap.release()
    assert gc.get_freeze_count() == 0
