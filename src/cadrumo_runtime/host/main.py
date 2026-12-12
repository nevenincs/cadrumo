"""Compose native runtime ownership and bounded public transport readiness."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Callable, Mapping
from functools import partial
from importlib.metadata import version
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

from cadrumo.core.async_cleanup import AsyncResourceCleanupError, async_cleanup_failures, has_async_cleanup_failure
from cadrumo.core.child_console import isolate_child_consoles
from cadrumo.core.config import override_settings
from cadrumo.core.diagnostic_log import diagnostic_error_fields, diagnostic_event, diagnostic_process, diagnostic_scope
from cadrumo.core.errors.hierarchy import CoreValidationError
from cadrumo.core.logging import configure_logging, flush_logging, get_logger, register_first_party_logger
from cadrumo.core.startup_phase_log import startup_phase
from cadrumo.core.terminal_encoding import encode_terminal_text
from cadrumo.core.time.fixed_clock import FixedClock, admit_fixed_clock_from_environment, fixed_clock_refusal
from cadrumo.domain.calculations.registry.authority_location import published_authority_generation
from cadrumo_client.contracts.contracts import (
    ExitReason,
    RefusalCode,
    RefusalError,
    ShutdownIncompleteError,
    refusal_exit_reason,
)
from cadrumo_client.contracts.login import LoginInventory
from cadrumo_client.transport.posix import posix_owner_uid
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.transport_cleanup import TransportCleanup
from cadrumo_client.transport.windows import WindowsEndpoint

from ..adapters.boot_record import RuntimeBootRecordPublication, current_runtime_boot_record
from ..adapters.linux_login import linux_login_inventory
from ..adapters.login_policy import compose_runtime_login_policy
from ..adapters.server import RuntimeTransportServer
from ..adapters.windows_login import windows_login_inventory
from ..adapters.windows_session_notifications import WindowsSessionNotifications
from .archive_snapshot_sweep import sweep_archive_snapshots_at_boot
from .caller_owned import CallerOwnedRuntime, configured_storage_root
from .profile_connections import RuntimeProfileConnections
from .shutdown import RuntimeShutdownEvent, RuntimeShutdownWatchdog, RuntimeStop, terminate_runtime
from .supervised_channel import (
    SupervisedRuntime,
    SupervisorChannel,
    route_diagnostics_to_redacted_logging,
    take_supervisor_streams,
)
from .supervised_protocol import RuntimeReady

_LOGGER = get_logger(__name__)


def _accept_console_interrupts() -> None:
    """Clear an inherited Windows "ignore Ctrl+C" flag so a console stop reaches the drain."""
    if sys.platform != "win32":
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # A NULL handler with FALSE restores normal Ctrl+C processing for this
    # process. A launcher that started it in a new process group, or that
    # itself ignored Ctrl+C, would otherwise leave every console stop unseen.
    if not kernel32.SetConsoleCtrlHandler(None, False):
        _LOGGER.warning("runtime could not restore console Ctrl+C processing")


def _configure_runtime_logging(root: Path) -> None:
    register_first_party_logger("cadrumo_runtime")
    register_first_party_logger("cadrumo_client")
    # The log sits beneath the root native owner verification accepted, which an
    # explicit runtime argument can place elsewhere than the ambient setting.
    with override_settings(cadrumo_storage_root=root):
        configure_logging()


def _runtime_login_inventory(
    endpoint: WindowsEndpoint | PosixEndpoint,
) -> Callable[[], LoginInventory] | None:
    if isinstance(endpoint, WindowsEndpoint):
        return partial(windows_login_inventory, expected_owner=endpoint.os_owner_id)
    if sys.platform == "linux":
        return partial(linux_login_inventory, expected_owner=str(posix_owner_uid()))
    return None


def admitted_fixed_clock(root: Path, environ: Mapping[str, str]) -> FixedClock | None:
    """Read the fixed-clock launch slots once at process entry, refusing an unbound value.

    A refusal is the runtime's root-mismatch refusal: the slots name a clock
    for a root this runtime may not run on that way, and the window reports it
    as the runtime being unavailable. The check names the exact cause.
    """
    try:
        return admit_fixed_clock_from_environment(environ, pinned_root=root)
    except CoreValidationError as error:
        refusal = fixed_clock_refusal(error)
        if refusal is None:
            raise
        raise RefusalError(RefusalCode.ROOT_MISMATCH, check=refusal.value) from error


def _serve_transport(
    endpoint: WindowsEndpoint | PosixEndpoint,
    installed_version: str,
    stop: Event | RuntimeShutdownEvent,
    profiles: RuntimeProfileConnections,
    boot_id: UUID,
    attach: Callable[[RuntimeTransportServer], None] | None = None,
) -> None:
    fixed_clock = profiles.fixed_clock
    try:
        server = RuntimeTransportServer(
            endpoint,
            product_version=installed_version,
            stop=stop,
            profiles=profiles,
            boot_id=boot_id,
            authority_generation=published_authority_generation(),
            fixed_clock_instant=None if fixed_clock is None else fixed_clock.instant,
        )
        if attach is not None:
            attach(server)
        server.serve()
    except ShutdownIncompleteError:
        # Never release the owner lock while callbacks, constructors or
        # uncontained descendants still belong to this runtime.
        terminate_runtime(ExitReason.DRAIN_WATCHDOG)


def _serve_runtime_endpoint(
    options: argparse.Namespace,
    root: Path,
    endpoint: WindowsEndpoint | PosixEndpoint,
    installed_version: str,
    stop: RuntimeStop,
    previous: Mapping[signal.Signals, Any],
    supervision: SupervisedRuntime | CallerOwnedRuntime | None,
    fixed_clock: FixedClock | None,
) -> None:
    if options.storage_identity is not None and endpoint.storage_identity != options.storage_identity:
        raise RefusalError(RefusalCode.ROOT_MISMATCH)
    _configure_runtime_logging(root)
    for number in previous:
        signal.signal(number, lambda _number, _frame: stop.request(ExitReason.SIGNAL_STOP))
    boot_id = uuid4()
    login_policy = compose_runtime_login_policy(
        os_owner_id=endpoint.os_owner_id if isinstance(endpoint, WindowsEndpoint) else str(posix_owner_uid()),
        runtime_boot_id=boot_id,
        stop=stop,
        native_inventory=_runtime_login_inventory(endpoint),
    )
    profiles = RuntimeProfileConnections(
        storage_root=root,
        storage_identity=endpoint.storage_identity,
        runtime_boot_id=boot_id,
        stop=stop,
        capture_login=login_policy.capture,
        login_inventory=login_policy.inventory,
        os_owner_id=endpoint.os_owner_id if isinstance(endpoint, WindowsEndpoint) else str(posix_owner_uid()),
        fixed_clock=fixed_clock,
    )
    attach = None
    publication = None
    if isinstance(supervision, CallerOwnedRuntime):
        attach = partial(
            supervision.attach,
            pid=os.getpid(),
            version=installed_version,
            storage_identity=endpoint.storage_identity,
        )
    elif supervision is not None:
        ready = RuntimeReady(
            boot_id=boot_id,
            pid=os.getpid(),
            version=installed_version,
            storage_identity=endpoint.storage_identity,
            admission=login_policy.admission,
        )
        publication = RuntimeBootRecordPublication(
            storage_root=root,
            record=current_runtime_boot_record(
                boot_id=boot_id, version=installed_version, admission=login_policy.admission
            ),
        )
        attach = partial(supervision.attach, profiles=profiles, ready=ready, publish_boot_record=publication.publish)
    with startup_phase(_LOGGER, "archive_snapshot_sweep"):
        sweep_archive_snapshots_at_boot(root)
    with startup_phase(_LOGGER, "registry_prepare"):
        profiles.prepare_registry()
    with startup_phase(_LOGGER, "credential_prune"):
        profiles.prune_credentials()
    # Logon and logoff wake the lifecycle pass; a screen lock does not. Where
    # Windows will not report them, the pass observes logins on an interval instead.
    notifications = WindowsSessionNotifications(profiles.os_session_changed)
    profiles.session_changes_pushed(notifications.start())
    with RuntimeShutdownWatchdog(stop, timeout=RuntimeTransportServer.DRAIN_SECONDS + 2):
        try:
            _serve_transport(endpoint, installed_version, stop, profiles, boot_id, attach)
        finally:
            notifications.close()
            if publication is not None:
                _withdraw_boot_record(publication)


def _withdraw_boot_record(publication: RuntimeBootRecordPublication) -> None:
    try:
        publication.withdraw()
    except RefusalError as error:
        # A record left behind names a dead process, which adoption refuses.
        _LOGGER.warning("runtime boot record was not removed", exc_info=error)


def _release_runtime_endpoint(
    endpoint: WindowsEndpoint | PosixEndpoint,
    owner: TransportCleanup,
    primary_errors: list[BaseException],
) -> None:
    if sys.platform != "win32":
        endpoint.close()
        return
    try:
        owner.close_now()
    except BaseException as failure:
        retained = AsyncResourceCleanupError(
            (owner,), (failure,), retry_task_name="runtime-endpoint-release", close_attempts=1
        )
        if not primary_errors:
            raise retained from failure
        primary_error = primary_errors[0]
        for previous_failure in async_cleanup_failures(primary_error):
            retained = previous_failure.merged_with(retained)
        primary_error.__dict__["async_cleanup_error"] = retained
        if isinstance(primary_error.__dict__.get("cleanup_error"), AsyncResourceCleanupError):
            primary_error.__dict__["cleanup_error"] = retained


def _run_runtime_owner(
    options: argparse.Namespace,
    stop: RuntimeStop,
    previous: Mapping[signal.Signals, Any],
    supervision: SupervisedRuntime | CallerOwnedRuntime | None,
) -> ExitReason:
    installed_version = version("cadrumo")
    if options.expected_version is not None and options.expected_version != installed_version:
        raise RefusalError(RefusalCode.VERSION_MISMATCH)
    root = configured_storage_root() if options.configured_root else Path(options.storage_root)
    if not root.is_absolute():
        raise RefusalError(RefusalCode.ROOT_MISMATCH)
    # Once, before the endpoint exists: the instant is fixed for this runtime's lifetime.
    fixed_clock = admitted_fixed_clock(root, os.environ)
    endpoint = WindowsEndpoint(storage_root=root) if sys.platform == "win32" else PosixEndpoint(storage_root=root)
    owner = TransportCleanup(endpoint)
    primary_errors: list[BaseException] = []
    try:
        _serve_runtime_endpoint(options, root, endpoint, installed_version, stop, previous, supervision, fixed_clock)
    except BaseException as error:
        primary_errors.append(error)
        raise
    finally:
        _release_runtime_endpoint(endpoint, owner, primary_errors)
    # Serving returns only after a stop; a stop that named no reason is a defect.
    return stop.reason or ExitReason.UNEXPECTED_FAILURE


def run(options: argparse.Namespace) -> int:
    """Run one user/root owner with independent profile admission; return its exit reason code."""
    with diagnostic_process("runtime"), diagnostic_scope():
        diagnostic_event(_LOGGER, "runtime_process_started", level=10)
        try:
            exit_code = _run_process(options)
        except BaseException as error:
            diagnostic_event(
                _LOGGER,
                "runtime_process_failed",
                fields={
                    **diagnostic_error_fields(error),
                    "outcome": "failed",
                    "reason_code": "unexpected_runtime_failure",
                },
                level=40,
                primary_error=error,
            )
            raise
        diagnostic_event(
            _LOGGER,
            "runtime_process_exited",
            fields={"exit_code": exit_code, "outcome": "exited"},
            level=10
            if exit_code
            in {
                int(ExitReason.SUPERVISOR_STOP),
                int(ExitReason.SIGNAL_STOP),
                int(ExitReason.SESSION_END_SETTLE),
            }
            else 40,
        )
        return exit_code


def _run_process(options: argparse.Namespace) -> int:
    _accept_console_interrupts()
    stop = RuntimeStop()
    if options.configured_root:
        caller = CallerOwnedRuntime(stop)
        caller.start()
        return _run_runtime(options, stop, caller)
    if not options.supervised:
        return _run_runtime(options, stop, None)
    # The manager's console stop must reach this process alone.
    isolate_child_consoles()
    exit_code = int(ExitReason.UNEXPECTED_FAILURE)
    supervision: SupervisedRuntime | None = None
    try:
        # Take the launch streams before anything can start a child process.
        supervision = SupervisedRuntime(stop, SupervisorChannel(take_supervisor_streams(), logger=_LOGGER))
        route_diagnostics_to_redacted_logging(_LOGGER)
        supervision.start()
        exit_code = _run_runtime(options, stop, supervision)
    except Exception as error:
        # The supervisor receives only the reason code; the redacted log keeps the cause.
        _LOGGER.error("supervised runtime ended by an unexpected failure", exc_info=error)
    if supervision is not None:
        supervision.finish(exit_code)
    return exit_code


def _run_runtime(
    options: argparse.Namespace, stop: RuntimeStop, supervision: SupervisedRuntime | CallerOwnedRuntime | None
) -> int:
    previous = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        return int(_run_runtime_owner(options, stop, previous, supervision))
    except RefusalError as error:
        diagnostic_event(
            _LOGGER,
            "runtime_owner_refused",
            fields={**diagnostic_error_fields(error), "reason_code": error.reason.value, "outcome": "refused"},
            level=30,
            primary_error=error,
        )
        if sys.platform == "win32" and has_async_cleanup_failure(error):
            raise
        # Diagnostics reach stderr on a delivery thread; drain them so the
        # refusal reason stays the line after the event that announced it.
        flush_logging()
        sys.stderr.write(encode_terminal_text(error.reason.value) + "\n")
        return int(refusal_exit_reason(error.reason))
    except KeyboardInterrupt as error:
        if sys.platform == "win32" and has_async_cleanup_failure(error):
            raise
        return int(ExitReason.SIGNAL_STOP)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
