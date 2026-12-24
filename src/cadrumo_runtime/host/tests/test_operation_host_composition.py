"""The operation host composes its registry once, ahead of a person's first operation or on it.

A person's sign-in never waits for the registry. Once it is answered, the
composition starts off the service loop, and the first operation joins it or
composes itself; every concurrent caller joins that one composition, and
shutdown waits for it, so one worker never holds two supervisors or releases
its authority lease under a composition still using it. An idle worker imports
the composition's graph beforehand: a composition waits for that import, a
sign-in does not.

The composition itself is replaced here: these cases isolate the host's own
once-only and shutdown bookkeeping, which is independent of what is composed.
"""

from __future__ import annotations

import asyncio
import pkgutil
import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

import pytest

from cadrumo.application.operations.composition import OperationComposedServices
from cadrumo.application.operations.drain import OperationDrainResult
from cadrumo.core.deferred_models import named_models
from cadrumo.domain.calculations.registry import profile_grounding
from cadrumo.domain.calculations.registry.tests.shared_authority_isolation import isolated_shared_authority
from cadrumo.domain.deadlines import engine
from cadrumo.entrypoints.first_read_models import FIRST_READ_MODELS
from cadrumo_client.contracts.automation_codes import AutomationCustodyError

from .. import operation_host
from ..first_operation_models import imported_models
from ..operation_host import _RUNTIME_FIRST_READ_MODELS, ProfileWorkerOperationHost

if TYPE_CHECKING:
    from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody

    from ...adapters.worker_authorization_client import WorkerAuthorizationClient

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


class _Supervisor:
    def in_flight_operation_count(self) -> int:
        return 0


class _Submission:
    supervisor = _Supervisor()


class _Services:
    """The members the host reads from a composed graph outside an operation."""

    submission = _Submission()

    def __init__(self) -> None:
        self.drained: list[timedelta] = []
        self.adoptions = 0
        self.adoption_fails = False

    def adopt_profile_store(self) -> None:
        self.adoptions += 1
        if self.adoption_fails:
            raise RuntimeError("adoption failed")

    async def drain(self, timeout: timedelta) -> OperationDrainResult:
        self.drained.append(timeout)
        return OperationDrainResult(unresolved=(), recovery_required=())


class _GatedHost(ProfileWorkerOperationHost):
    """Count compositions and hold each one until the case releases it."""

    def __init__(self, *, failures: int = 0, after_composition: Callable[[], None] | None = None) -> None:
        # Neither is read: composition bookkeeping and shutdown never touch custody or the runtime.
        super().__init__(
            cast("ProfileWorkerCustody", object()),
            authorization=cast("WorkerAuthorizationClient", object()),
            after_composition=after_composition,
        )
        self.started = threading.Event()
        self.unblock = threading.Event()
        self.compositions = 0
        self._failures = failures

    @override
    def _compose(self) -> OperationComposedServices:
        self.compositions += 1
        self.started.set()
        self.unblock.wait(timeout=30)
        if self.compositions <= self._failures:
            raise RuntimeError("composition failed")
        return cast("OperationComposedServices", _Services())


def test_concurrent_first_operations_share_one_composition_off_the_loop() -> None:
    host = _GatedHost()

    async def two_first_operations() -> tuple[OperationComposedServices, OperationComposedServices]:
        first = asyncio.create_task(host.composed_off_loop())
        second = asyncio.create_task(host.composed_off_loop())
        assert await asyncio.to_thread(host.started.wait, 30)
        # The loop still runs other work while both callers wait.
        await asyncio.sleep(0)
        assert not first.done() and not second.done()
        host.unblock.set()
        return await first, await second

    first, second = asyncio.run(two_first_operations())

    assert host.compositions == 1
    assert first is second is host.composed()
    assert host.in_flight_operation_count() == 0


def test_a_host_without_operations_never_composes() -> None:
    host = _GatedHost()

    result = asyncio.run(host.close())

    assert host.compositions == 0
    assert not result.needs_containment


def test_shutdown_waits_for_a_composition_under_way_and_drains_it() -> None:
    host = _GatedHost()
    composing = threading.Thread(target=host.composed)
    composing.start()
    assert host.started.wait(timeout=30)

    async def close_while_composing() -> OperationDrainResult:
        closing = asyncio.create_task(host.close())
        await asyncio.sleep(0.05)
        assert not closing.done(), "shutdown released the host while its composition still ran"
        host.unblock.set()
        return await closing

    result = asyncio.run(close_while_composing())
    composing.join(timeout=30)

    assert not result.needs_containment
    services = cast("_Services", host.services)
    assert services.drained == [timedelta(seconds=5)]
    with pytest.raises(AutomationCustodyError):
        host.composed()


def test_a_failed_composition_is_raised_and_the_next_caller_composes_again() -> None:
    host = _GatedHost(failures=1)
    host.unblock.set()

    with pytest.raises(RuntimeError, match="composition failed"):
        host.composed()
    assert host.composed() is host.services
    assert host.compositions == 2


class _GatedImports:
    """Stand in for the idle import of the composition graph and hold it until the case releases it."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.unblock = threading.Event()
        self.imported: list[str] = []

    def __call__(self, name: str) -> object:
        self.started.set()
        self.unblock.wait(timeout=30)
        self.imported.append(name)
        return object()


def test_a_composition_waits_for_the_idle_imports_under_way(monkeypatch: pytest.MonkeyPatch) -> None:
    imports = _GatedImports()
    monkeypatch.setattr(operation_host, "import_module", imports)
    host = _GatedHost()
    host.unblock.set()
    warming = threading.Thread(target=host.warm_imports)
    warming.start()
    assert imports.started.wait(timeout=30)
    composing = threading.Thread(target=host.composed)
    composing.start()

    composing.join(timeout=0.2)
    assert composing.is_alive() and host.compositions == 0, "a composition raced the idle imports"
    imports.unblock.set()
    warming.join(timeout=30)
    composing.join(timeout=30)

    assert host.compositions == 1
    assert imports.imported, "the idle warm-up imported nothing"


def _scanned_entrypoint_compositions() -> tuple[str, ...]:
    """Name each composition module the tax entrypoints package holds, sorted."""
    import cadrumo.entrypoints as entrypoints

    return tuple(
        sorted(
            f"{entrypoints.__name__}.{info.name}"
            for info in pkgutil.iter_modules(entrypoints.__path__)
            if "composition" in info.name
        )
    )


def test_the_generated_family_modules_are_the_manifest_families_and_the_entrypoint_compositions() -> None:
    from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest
    from cadrumo.application.operations.operation_family_modules import (
        ENTRYPOINT_COMPOSITION_MODULES,
        OPERATION_FAMILY_MODULES,
    )

    families = tuple(
        dict.fromkeys(
            name
            for entry in load_operation_contract_manifest().entries.values()
            for name in (f"cadrumo.{entry.group}", entry.module)
        )
    )
    assert families == OPERATION_FAMILY_MODULES
    assert _scanned_entrypoint_compositions() == ENTRYPOINT_COMPOSITION_MODULES


def test_an_idle_worker_imports_every_operation_family_and_after_an_admission_waits_for_the_store_adoption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cadrumo.application.operations.contract_manifest import load_operation_contract_manifest

    families = {
        name
        for entry in load_operation_contract_manifest().entries.values()
        for name in (f"cadrumo.{entry.group}", entry.module)
    }
    imported: list[str] = []
    monkeypatch.setattr(operation_host, "import_module", imported.append)
    monkeypatch.setattr(engine, "DEADLINE_WINDOW_INDEX", OrderedDict())
    _GatedHost().warm_imports()
    assert engine.DEADLINE_WINDOW_INDEX, "an idle worker left the first calendar its deadline windows to derive"
    deferred = [
        f"{model.__module__}.{model.__name__}"
        for model in named_models(imported_models((*FIRST_READ_MODELS, *_RUNTIME_FIRST_READ_MODELS)))
        if not model.__pydantic_complete__
    ]
    assert not deferred, f"an idle worker left a first read to build {deferred}"
    assert families <= set(imported), "an operation family was left for the person's first act to import"
    compositions = set(_scanned_entrypoint_compositions())
    assert "cadrumo.entrypoints.live_state_composition" in compositions
    assert compositions <= set(imported), "a composition module was left for the person's first act to import"

    imports = _GatedImports()
    monkeypatch.setattr(operation_host, "import_module", imports)
    engine.DEADLINE_WINDOW_INDEX.clear()
    admitted = _GatedHost()
    admitted.unblock.set()

    async def admitted_while_importing() -> None:
        warming = asyncio.create_task(asyncio.to_thread(admitted.warm_imports))
        assert await asyncio.to_thread(imports.started.wait, 30)
        # A person is admitted while the composition's own graph is still loading.
        admitted.start_composition_ahead()
        imports.unblock.set()
        await warming
        await admitted.close()

    adopted_at_import: dict[str, bool] = {}

    def recorded(name: str) -> object:
        adoption = admitted._profile_store_adoption
        adopted_at_import[name] = adoption is not None and adoption.done()
        return imports(name)

    monkeypatch.setattr(operation_host, "import_module", recorded)
    asyncio.run(admitted_while_importing())
    composition = set(operation_host._COMPOSITION_MODULES)
    assert composition <= set(imports.imported), "the idle worker skipped the composition's own graph"
    # The families still load, but only once the store adoption every act waits for is done.
    assert families <= set(imports.imported), "an admitted person's first acts were left the families to import"
    assert all(done for name, done in adopted_at_import.items() if name not in composition)
    assert not engine.DEADLINE_WINDOW_INDEX, "a worker prepared public facts against an admitted person"


def test_a_sign_in_reads_the_authority_while_the_idle_imports_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    imports = _GatedImports()
    monkeypatch.setattr(operation_host, "import_module", imports)
    with isolated_shared_authority(tmp_path):
        host = _GatedHost()
        warming = threading.Thread(target=host.warm_imports)
        warming.start()
        assert imports.started.wait(timeout=30)
        decoded: list[object] = []
        signing_in = threading.Thread(target=lambda: decoded.append(host.profile_decode_context()))
        signing_in.start()

        signing_in.join(timeout=30)
        try:
            assert decoded, "a sign-in's profile decode waited for the idle imports"
        finally:
            imports.unblock.set()
            warming.join(timeout=30)
            asyncio.run(host.close())


def test_a_composed_host_warms_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    imports = _GatedImports()
    imports.unblock.set()
    monkeypatch.setattr(operation_host, "import_module", imports)
    host = _GatedHost()
    host.unblock.set()
    host.composed()

    host.warm_imports()

    assert imports.imported == []


def test_an_admitted_person_composes_once_ahead_and_the_first_operation_joins_that_composition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(profile_grounding, "_grounding_index_cache", {})
    with isolated_shared_authority(tmp_path):
        host = _GatedHost()

        async def admitted_then_first_operation() -> OperationComposedServices:
            host.start_composition_ahead()
            assert await asyncio.to_thread(host.started.wait, 30)
            first = asyncio.create_task(host.composed_off_loop())
            await asyncio.sleep(0.05)
            assert not first.done(), "the first operation composed apart from the admission's composition"
            host.unblock.set()
            ahead = host._composition_ahead
            assert ahead is not None
            await ahead
            services = await first
            # The first act's own upgrade joins the one the admission started.
            await host._adopt_profile_store(services)
            await host.close()
            return services

        services = asyncio.run(admitted_then_first_operation())

    assert host.compositions == 1
    assert services is host.services
    # The admission brought the store to its layout ahead of the first act, once.
    assert cast("_Services", services).adoptions == 1
    # Admission walks nothing registry-wide: the grounding index waits for the read that needs it.
    assert profile_grounding._grounding_index_cache == {}


def test_the_after_composition_hook_runs_once_with_the_services_and_never_for_a_failed_composition() -> None:
    observed: list[bool] = []
    host = _GatedHost(failures=1, after_composition=lambda: observed.append(host.services is not None))
    host.unblock.set()
    with pytest.raises(RuntimeError):
        host.composed()
    assert observed == []

    services = host.composed()
    assert host.composed() is services

    assert observed == [True]
    asyncio.run(host.close())


class _PreparingHost(_GatedHost):
    """Record each preparation of the stored answers a Home read serves, without composing a profile."""

    def __init__(self, *, adoption_fails: bool = False) -> None:
        super().__init__()
        self.prepared = threading.Event()
        self.preparations = 0
        self._adoption_fails = adoption_fails

    @override
    def _compose(self) -> OperationComposedServices:
        services = super()._compose()
        cast("_Services", services).adoption_fails = self._adoption_fails
        return services

    @override
    def _prepare_stored_answers(self) -> None:
        self.preparations += 1
        self.prepared.set()


@pytest.mark.parametrize("adoption_fails", [False, True])
def test_a_sign_in_prepares_the_stored_answers_once_its_store_is_adopted(adoption_fails: bool) -> None:
    host = _PreparingHost(adoption_fails=adoption_fails)
    host.unblock.set()

    async def admitted() -> None:
        host.start_composition_ahead()
        ahead = host._composition_ahead
        assert ahead is not None
        await ahead
        services = host.services
        assert services is not None
        # The first act's own upgrade joins the admission's: the answers are prepared once.
        await host._adopt_profile_store(services)
        preparation = host._stored_answers_preparation
        if preparation is not None:
            await preparation
        await host.close()

    asyncio.run(admitted())

    assert host.preparations == (0 if adoption_fails else 1)
