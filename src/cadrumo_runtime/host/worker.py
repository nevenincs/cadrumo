"""Installed profile worker: native parent verification precedes all private custody."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import BinaryIO, Literal, cast
from uuid import UUID

from cadrumo.adapters.persistence.storage.master_key.profile_worker_custody import ProfileWorkerCustody
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.async_cleanup import AsyncCloseable, AsyncResourceCleanupError, close_async_resources
from cadrumo.core.config import override_settings
from cadrumo.core.diagnostic_log import diagnostic_error_fields, diagnostic_event, diagnostic_process, diagnostic_scope
from cadrumo.core.errors.hierarchy import CoreValidationError
from cadrumo.core.logging import configure_logging, get_logger, register_first_party_logger
from cadrumo.core.storage_environment import withheld_child_settings
from cadrumo.core.time.fixed_clock import FixedClock, admit_fixed_clock_from_environment, fixed_clock_refusal
from cadrumo.entrypoints.adapter_composition import profile_adapter_composition
from cadrumo.entrypoints.exchange_rate_composition import live_exchange_rate_composition
from cadrumo_client.contracts.automation_codes import AutomationCustodyError
from cadrumo_client.contracts.contracts import ClientHello, RefusalCode, RefusalError
from cadrumo_client.contracts.deadline_budget import DEFAULT_TIMEOUT_POLICY, TimeoutDeadline
from cadrumo_client.contracts.worker_identity import ProfileWorkerIdentity
from cadrumo_client.transport.frame_io import read_document, write_document
from cadrumo_client.transport.framing import VerifiedConnection
from cadrumo_client.transport.transport_cleanup import TransportCleanup

from ..adapters.worker_authorization_client import WorkerAuthorizationClient
from ..adapters.worker_native_identity import worker_operation_namespace, worker_proof_namespace, worker_read_namespace
from ..adapters.worker_transport import WorkerChannel, worker_endpoint
from . import worker_cleanup, worker_service
from .operation_host import ProfileWorkerOperationHost
from .profile_login import ProfileWorkerHumanLogin
from .second_process import SECOND_PROCESS_ARGUMENT, WorkerSecondProcess
from .warm_heap import WarmHeapFreeze
from .worker_stall_watchdog import watch_event_loop
from .worker_view_stream import WorkerViewStreams, require_native_parent

_LOGGER = get_logger(__name__)

# Every read of a profile runs as a thread of this one interpreter, and each
# time a read blocks in the kernel it gives the interpreter up and must take it
# back. Beside a thread that never blocks, taking it back waits a whole switch
# interval, and on Windows any wait of a millisecond or more lasts a timer tick
# (about 15.6 ms): a read with a few hundred kernel calls then took seconds.
# Below a millisecond the waiter asks the running thread to yield at once. The
# interval is shortened only once the registry is composed: the composition is
# one long CPU-bound task every first act waits for, and yielding it at once to
# every wake slowed the first read after sign-in by more than half a second.
_WORKER_SWITCH_INTERVAL_SECONDS = 0.0001


def _shorten_switch_interval() -> None:
    sys.setswitchinterval(_WORKER_SWITCH_INTERVAL_SECONDS)


@contextmanager
def installed_profile_worker_composition() -> Generator[None]:
    """Bind the installed worker's persistence and live reference-rate dependencies."""
    with profile_adapter_composition(), live_exchange_rate_composition():
        yield


@dataclass(slots=True)
class _WorkerRunResources:
    """Resources acquired incrementally so every partial handshake remains releasable."""

    channel: WorkerChannel | None = None
    operation_channel: WorkerChannel | None = None
    read_channel: WorkerChannel | None = None
    proof_channel: WorkerChannel | None = None
    custody: ProfileWorkerCustody | None = None
    channel_release: TransportCleanup | None = None
    operation_channel_release: TransportCleanup | None = None
    read_channel_release: TransportCleanup | None = None
    proof_channel_release: TransportCleanup | None = None
    handshake_release: TransportCleanup | None = None
    endpoint_releases: list[AsyncCloseable] = field(default_factory=list)
    timeout: TimeoutDeadline = field(default_factory=DEFAULT_TIMEOUT_POLICY.deadline)


def admitted_worker_fixed_clock(storage_root: Path, environ: Mapping[str, str]) -> FixedClock | None:
    """Repeat the runtime's fixed-clock checks at worker entry, refusing to start on any failure.

    The worker trusts no relayed value: the slots must still name this
    worker's pinned root, never the channel default, and agree with the root's
    marker, exactly as its runtime admitted them.
    """
    try:
        return admit_fixed_clock_from_environment(environ, pinned_root=storage_root)
    except CoreValidationError as error:
        refusal = fixed_clock_refusal(error)
        if refusal is None:
            raise
        raise RefusalError(RefusalCode.ROOT_MISMATCH, check=refusal.value) from error


def _parse_worker_arguments(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--storage-root", required=True, type=Path)
    parser.add_argument("--worker-id", required=True, type=UUID)
    parser.add_argument("--parent-pid", required=True, type=int)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument(SECOND_PROCESS_ARGUMENT, dest="second_process", action="store_true")
    return parser.parse_args(arguments)


def _open_control_channel(options: argparse.Namespace, resources: _WorkerRunResources) -> ProfileWorkerIdentity:
    endpoint = worker_endpoint(storage_root=options.storage_root, worker_namespace=options.worker_id)
    resources.endpoint_releases.append(worker_cleanup.WorkerRelease(lambda: asyncio.to_thread(endpoint.close)))
    channel = endpoint.connect(timeout=resources.timeout.remaining_seconds())
    resources.channel = channel
    channel_release = TransportCleanup(channel)
    resources.channel_release = channel_release
    require_native_parent(channel, options.parent_pid)
    deadline = resources.timeout.instant
    resources.handshake_release = channel_release
    connection = VerifiedConnection(
        channel,
        expected=ClientHello(product_version=options.expected_version, storage_identity=endpoint.storage_identity),
        deadline=deadline,
    )
    resources.handshake_release = None
    identity = read_document(channel, ProfileWorkerIdentity, deadline=deadline)
    if (
        identity.worker_id != options.worker_id
        or identity.runtime_boot_id != connection.hello.boot_id
        or identity.binding.os_owner_id != channel.peer.os_owner_id
    ):
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    custody = ProfileWorkerCustody(identity, storage_root=options.storage_root)
    resources.custody = custody
    write_document(channel, identity, deadline=deadline)
    return identity


_SiblingChannel = Literal["operation", "read", "proof"]


def _open_sibling_channel(
    options: argparse.Namespace, resources: _WorkerRunResources, identity: ProfileWorkerIdentity, role: _SiblingChannel
) -> None:
    """Connect one further channel, admitted only from the control channel's peer, native parent and runtime boot."""
    channel = cast(WorkerChannel, resources.channel)
    namespace = {
        "operation": worker_operation_namespace,
        "read": worker_read_namespace,
        "proof": worker_proof_namespace,
    }[role]
    operation_endpoint = worker_endpoint(
        storage_root=options.storage_root, worker_namespace=namespace(identity.worker_id)
    )
    resources.endpoint_releases.append(
        worker_cleanup.WorkerRelease(lambda: asyncio.to_thread(operation_endpoint.close))
    )
    operation_channel = operation_endpoint.connect(timeout=resources.timeout.remaining_seconds())
    if role == "proof":
        resources.proof_channel = operation_channel
    elif role == "read":
        resources.read_channel = operation_channel
    else:
        resources.operation_channel = operation_channel
    operation_channel_release = TransportCleanup(operation_channel)
    if role == "proof":
        resources.proof_channel_release = operation_channel_release
    elif role == "read":
        resources.read_channel_release = operation_channel_release
    else:
        resources.operation_channel_release = operation_channel_release
    if operation_channel.peer != channel.peer:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    require_native_parent(operation_channel, options.parent_pid)
    deadline = resources.timeout.instant
    resources.handshake_release = operation_channel_release
    verified = VerifiedConnection(
        operation_channel,
        expected=ClientHello(
            product_version=options.expected_version, storage_identity=operation_endpoint.storage_identity
        ),
        deadline=deadline,
    )
    resources.handshake_release = None
    if (
        verified.hello.boot_id != identity.runtime_boot_id
        or read_document(operation_channel, ProfileWorkerIdentity, deadline=deadline) != identity
    ):
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    write_document(operation_channel, identity, deadline=deadline)


async def serve_watched(
    channel: WorkerChannel,
    operation_channel: WorkerChannel,
    read_channel: WorkerChannel,
    proof_channel: WorkerChannel,
    custody: ProfileWorkerCustody,
    human: ProfileWorkerHumanLogin,
    operations: ProfileWorkerOperationHost,
) -> None:
    """Serve private channels while a stalled loop leaves every thread's stack on disk."""
    async with watch_event_loop():
        await worker_service.serve(channel, operation_channel, read_channel, proof_channel, custody, human, operations)


def _serve_connected_worker(
    options: argparse.Namespace,
    resources: _WorkerRunResources,
    identity: ProfileWorkerIdentity,
    composition_factory: Callable[[], AbstractContextManager[None]] | None,
    fixed_clock: FixedClock | None,
) -> None:
    channel = cast(WorkerChannel, resources.channel)
    operation_channel = cast(WorkerChannel, resources.operation_channel)
    read_channel = cast(WorkerChannel, resources.read_channel)
    proof_channel = cast(WorkerChannel, resources.proof_channel)
    custody = cast(ProfileWorkerCustody, resources.custody)
    with ExitStack() as composition:
        composition.enter_context(
            override_settings(
                cadrumo_storage_root=options.storage_root,
                cadrumo_active_profile=str(identity.binding.profile_id),
            )
        )
        # The worker's settings now hold the relayed proxy; no child it starts inherits it.
        composition.enter_context(withheld_child_settings())
        configure_logging()
        diagnostic_event(_LOGGER, "profile_worker_admitted", fields={"parent_process_id": options.parent_pid}, level=10)
        composition.enter_context((composition_factory or installed_profile_worker_composition)())
        second_process = WorkerSecondProcess(
            identity,
            storage_root=options.storage_root,
            generation=lambda: operations.pinned().generation.logical_generation,
            caller=lambda admitted: operations.execution_caller(admitted),
        )
        custody.material_released = second_process.key_released
        operations = ProfileWorkerOperationHost(
            custody,
            authorization=WorkerAuthorizationClient(
                identity=identity, root=options.storage_root, parent_pid=options.parent_pid
            ),
            view_streams=WorkerViewStreams(
                storage_root=options.storage_root,
                identity=identity,
                parent_pid=options.parent_pid,
                product_version=options.expected_version,
            ),
            fixed_clock_instant=None if fixed_clock is None else fixed_clock.instant,
            warm_heap=WarmHeapFreeze(),
            after_composition=_shorten_switch_interval,
            second_process=second_process,
        )
        human = ProfileWorkerHumanLogin(custody, decode=operations.profile_decode_context)
        asyncio.run(serve_watched(channel, operation_channel, read_channel, proof_channel, custody, human, operations))


def _run_worker(
    options: argparse.Namespace,
    resources: _WorkerRunResources,
    composition_factory: Callable[[], AbstractContextManager[None]] | None,
    pipes: tuple[BinaryIO, BinaryIO] | None,
) -> None:
    if options.expected_version != version("cadrumo"):
        raise RefusalError(RefusalCode.VERSION_MISMATCH)
    # Before any channel opens: a worker given an unbound fixed clock never starts.
    fixed_clock = admitted_worker_fixed_clock(options.storage_root, os.environ)
    if pipes is not None:
        from .second_process_reader import serve_second_process

        serve_second_process(
            pipes,
            storage_root=options.storage_root,
            worker_id=options.worker_id,
            fixed_clock_instant=None if fixed_clock is None else fixed_clock.instant,
            composition=composition_factory or installed_profile_worker_composition,
        )
        return
    identity = _open_control_channel(options, resources)
    _open_sibling_channel(options, resources, identity, "operation")
    _open_sibling_channel(options, resources, identity, "read")
    _open_sibling_channel(options, resources, identity, "proof")
    _serve_connected_worker(options, resources, identity, composition_factory, fixed_clock)


def _collect_worker_failures(primary_error: BaseException | None) -> tuple[BaseException, ...]:
    if primary_error is None:
        return ()
    worker_cleanup.retain_task_failures(primary_error, ())
    failures: tuple[BaseException, ...] = (primary_error,)
    task_failures = primary_error.__dict__.get("worker_task_errors")
    if isinstance(task_failures, tuple):
        failures += tuple(
            failure for failure in cast(tuple[object, ...], task_failures) if isinstance(failure, BaseException)
        )
    return failures


def _release_attempted_handshakes(resources: _WorkerRunResources, failures: tuple[BaseException, ...]) -> None:
    # Framing already owns an attempted failure-close; do not make a second initial attempt.
    for failure in failures:
        displaced = failure.__dict__.get("_transport_cleanup")
        if not isinstance(displaced, TransportCleanup):
            continue
        if resources.channel_release is resources.handshake_release or displaced.resource is resources.channel:
            resources.channel_release = None
        if (
            resources.operation_channel_release is resources.handshake_release
            or displaced.resource is resources.operation_channel
        ):
            resources.operation_channel_release = None
        if (
            resources.read_channel_release is resources.handshake_release
            or displaced.resource is resources.read_channel
        ):
            resources.read_channel_release = None
        if (
            resources.proof_channel_release is resources.handshake_release
            or displaced.resource is resources.proof_channel
        ):
            resources.proof_channel_release = None


async def _close_worker_resources(resources: _WorkerRunResources, primary_error: BaseException | None) -> None:
    custody_release = None
    if resources.custody is not None:
        custody = resources.custody
        custody_release = worker_cleanup.WorkerRelease(lambda: asyncio.to_thread(custody.close))
    try:
        await close_async_resources(
            custody_release,
            resources.channel_release,
            resources.operation_channel_release,
            resources.read_channel_release,
            resources.proof_channel_release,
            *resources.endpoint_releases,
            task_name="profile-worker-exit-close",
            primary_error=primary_error,
        )
    finally:
        if primary_error is not None:
            worker_cleanup.retain_task_failures(primary_error, ())


def _release_worker_resources(resources: _WorkerRunResources, primary_error: BaseException | None) -> None:
    failures = _collect_worker_failures(primary_error)
    _release_attempted_handshakes(resources, failures)
    asyncio.run(_close_worker_resources(resources, primary_error))


def run(
    arguments: list[str] | None = None,
    *,
    composition_factory: Callable[[], AbstractContextManager[None]] | None = None,
) -> int:
    """Admit only an exact native runtime parent and a contained current-cohort worker."""
    pipes = None
    if SECOND_PROCESS_ARGUMENT in (sys.argv if arguments is None else arguments):
        # Only a second process loads its reader: the worker a person signs in to waits for no registry import.
        from .second_process_reader import take_worker_pipes

        # Its pipes leave the standard streams before anything can log to them.
        pipes = take_worker_pipes()
    register_first_party_logger("cadrumo_runtime")
    register_first_party_logger("cadrumo_client")
    with diagnostic_process("profile_worker"), diagnostic_scope():
        diagnostic_event(_LOGGER, "profile_worker_process_started", level=10)
        try:
            exit_code = _run_process(arguments, composition_factory=composition_factory, pipes=pipes)
        except BaseException as error:
            diagnostic_event(
                _LOGGER,
                "profile_worker_process_failed",
                fields={
                    **diagnostic_error_fields(error),
                    "outcome": "failed",
                    "reason_code": "unexpected_worker_failure",
                },
                level=40,
                primary_error=error,
            )
            raise
        diagnostic_event(
            _LOGGER,
            "profile_worker_process_exited",
            fields={"exit_code": exit_code, "outcome": "exited"},
            level=10 if exit_code == 0 else 40,
        )
        return exit_code


def _run_process(
    arguments: list[str] | None,
    *,
    composition_factory: Callable[[], AbstractContextManager[None]] | None,
    pipes: tuple[BinaryIO, BinaryIO] | None,
) -> int:
    options = _parse_worker_arguments(arguments)
    if sys.platform not in {"win32", "linux", "darwin"} or not sys.flags.isolated:
        return 2
    resources = _WorkerRunResources()
    refusal: RefusalError | AutomationCustodyError | ProfileAccessRefusedError | None = None
    try:
        _run_worker(options, resources, composition_factory, pipes)
    except (RefusalError, AutomationCustodyError, ProfileAccessRefusedError) as error:
        refusal = error
        for failure in _collect_worker_failures(error)[1:]:
            diagnostic_event(
                _LOGGER,
                "profile_worker_task_failed",
                fields=diagnostic_error_fields(failure),
                level=40,
                primary_error=error,
            )
        diagnostic_event(
            _LOGGER,
            "profile_worker_admission_refused",
            fields={
                **diagnostic_error_fields(error),
                "reason_code": error.reason.value
                if isinstance(error, (RefusalError, ProfileAccessRefusedError))
                else "automation_custody_refused",
                "outcome": "refused",
            },
            level=30,
            primary_error=error,
        )
    finally:
        _release_worker_resources(resources, sys.exception() or refusal)
    if refusal is not None:
        if isinstance(refusal.__dict__.get("async_cleanup_error"), AsyncResourceCleanupError):
            raise refusal
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
