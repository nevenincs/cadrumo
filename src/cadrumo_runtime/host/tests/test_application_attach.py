"""The desktop application attaches to a real runtime with no session, and only the desktop window attaches.

A real in-process runtime serves a real native endpoint. The desktop is a
separate process, started through a parent that exits at once, so that, as in
the product, it does not descend from the runtime. Native process identity,
ancestry and the transport are real. Two facts are held by the test: whether an
image is the package's desktop image (the installed verifier compares its
digest, which needs a package), and, for the hold child, the role argument its
real image is started with, which an interpreter cannot carry.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Thread
from typing import IO, Final, cast
from uuid import UUID, uuid4

import pytest

from cadrumo.core.async_cleanup import close_async_resources
from cadrumo.tests.process_support import fixture_arguments, fixture_environment, native_python, runtime_namespace_base
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessScope
from cadrumo_client.contracts.contracts import ByteChannel, RefusalCode
from cadrumo_client.contracts.login import LoginEvidence
from cadrumo_client.contracts.service_access import (
    InstalledParentImage,
    InstalledServiceDescriptor,
    VerifiedServicePeer,
)
from cadrumo_client.contracts.transport import ConnectionContext
from cadrumo_client.contracts.view_stream import SEDE_VIEW_DEFINITION_ID
from cadrumo_client.transport.installation import installation
from cadrumo_client.transport.posix_endpoint import PosixEndpoint
from cadrumo_client.transport.windows import WindowsEndpoint

from ...adapters import service_verification
from ...adapters.login import capture_runtime_login
from ...adapters.service_verification import native_process_identity
from ...adapters.tests.profile_worker_support import PROFILE_INPUT, NativeRuntimeFixtureOwner, owner_id, worker_profiles
from ...adapters.tests.retained_server import RetainedRuntimeTransportServer
from ..profile_connections import RuntimeProfileConnections
from .application_attach_peer import PEER_MODULE
from .test_profile_connections import LoginObservation

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.skipif(sys.platform not in ("win32", "linux", "darwin"), reason="reads native process ancestry"),
]

_ANSWER_SECONDS: Final = 30.0
_LOGIN_SECONDS: Final = 150.0
_ROLE: Final = ("--role", "runtime", "session", "hold")


def _interpreter() -> str:
    """The image this test process runs, which the desktop and its hold child run too."""
    return native_process_identity(os.getpid(), owner_id()).image


def _start_peer(*arguments: str) -> _Desktop:
    """Start the peer module with its standard streams on pipes this test holds; a thread owns its process."""
    commands_read, commands_write = os.pipe()
    answers_read, answers_write = os.pipe()
    started = Event()

    async def run() -> None:
        try:
            process = await asyncio.create_subprocess_exec(
                str(native_python()),
                *fixture_arguments(PEER_MODULE, *arguments),
                stdin=commands_read,
                stdout=answers_write,
                env=fixture_environment(),
            )
        finally:
            os.close(commands_read)
            os.close(answers_write)
            started.set()
        await process.wait()

    Thread(target=asyncio.run, args=(run(),), daemon=True).start()
    assert started.wait(_ANSWER_SECONDS)
    desktop = _Desktop(os.fdopen(commands_write, "w", encoding="utf-8"), os.fdopen(answers_read, encoding="utf-8"))
    desktop.pid = int(str(desktop.answer()["pid"]))
    return desktop


@dataclass
class _DesktopImage:
    """Name which image is the package's desktop image; the installed verifier hashes it, this compares paths."""

    image: str

    def installed_parent_image_matches(self, image_path: str, descriptor_path: str, image_digest: str) -> bool:
        return descriptor_path == self.image and Path(image_path).resolve() == Path(self.image).resolve()

    def verify_service(
        self, context: ConnectionContext, channel: ByteChannel, descriptor: InstalledServiceDescriptor
    ) -> VerifiedServicePeer | None:
        """The hold child runs the descriptor's image; only that comparison is held here."""
        pid = context.peer.process_id
        if descriptor.service_id != "desktop-session" or pid is None or context.peer != channel.peer:
            return None
        identity = native_process_identity(pid, context.peer.os_owner_id)
        if Path(identity.image).resolve() != Path(descriptor.launch_image).resolve():
            return None
        return VerifiedServicePeer(
            service_id=descriptor.service_id,
            descriptor_digest=descriptor.descriptor_digest,
            process_id=pid,
            process_incarnation=str(identity.born),
            image_path=identity.image,
            image_digest=descriptor.image_digest,
            connection_id=context.connection_id,
            runtime_boot_id=context.runtime_boot_id,
            image_identity="held-by-the-test",
        )

    def recheck_service(self, context: ConnectionContext, channel: ByteChannel, peer: VerifiedServicePeer) -> bool:
        return False

    def verify_descendant(
        self, context: ConnectionContext, channel: ByteChannel, service_peer: VerifiedServicePeer, group_id: UUID
    ) -> bool:
        return False


def _descriptor(image: str) -> InstalledServiceDescriptor:
    return InstalledServiceDescriptor(
        service_id="desktop-session",
        launch_image=image,
        launch_module="cadrumo_runtime.host.bootstrap",
        launch_arguments=_ROLE,
        image_digest="1" * 64,
        descriptor_digest="2" * 64,
        record_capabilities=(),
        operation_scope=AccessScope(
            operations=frozenset(),
            actions=frozenset(),
            disclosures=frozenset(),
            periods=None,
            allow_period_independent=True,
            allow_delegation=False,
        ),
        allowed_parent_images=(InstalledParentImage(launch_image=image, image_digest="3" * 64),),
    )


@dataclass
class _Runtime:
    root: Path
    namespace: str
    profiles: RuntimeProfileConnections
    verifier: _DesktopImage
    desktops: list[_Desktop] = field(default_factory=list)

    def desktop(self) -> _Desktop:
        """Start a desktop process that does not descend from this runtime."""
        desktop = _start_peer("orphan", "desktop", str(self.root), self.namespace, "test")
        self.desktops.append(desktop)
        return desktop


@dataclass
class _Desktop:
    commands: IO[str]
    answers: IO[str]
    pid: int = 0
    _lines: queue.Queue[str] = field(default_factory=queue.Queue)

    def __post_init__(self) -> None:
        Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.answers:
            self._lines.put(line)

    def answer(self, seconds: float = _ANSWER_SECONDS) -> dict[str, object]:
        return cast("dict[str, object]", json.loads(self._lines.get(timeout=seconds)))

    def ask(self, command: str, *lines: str, seconds: float = _ANSWER_SECONDS) -> dict[str, object]:
        self.commands.write("\n".join((command, *lines)) + "\n")
        self.commands.flush()
        return self.answer(seconds)

    def end(self) -> None:
        """Close the desktop's input, its signal to exit, and wait until the process is gone."""
        if not self.commands.closed:
            self.commands.close()
        deadline = time.monotonic() + _ANSWER_SECONDS
        while _running(self.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _running(self.pid)


def _running(pid: int) -> bool:
    try:
        native_process_identity(pid, owner_id())
    except Exception:
        return False
    return True


@contextmanager
def _serving(
    root: Path,
    endpoint: WindowsEndpoint | PosixEndpoint,
    namespace: str,
    *,
    descriptor: bool = True,
    capture_login: Callable[[ByteChannel], LoginEvidence] | None = None,
) -> Generator[_Runtime]:
    stop, boot = Event(), uuid4()
    verifier = _DesktopImage(_interpreter())
    profiles = RuntimeProfileConnections(
        storage_root=root,
        storage_identity=endpoint.storage_identity,
        runtime_boot_id=boot,
        stop=stop,
        capture_login=capture_login or capture_runtime_login,
        service_descriptors=(_descriptor(verifier.image),) if descriptor else (),
        service_verifier=verifier,
    )
    server = RetainedRuntimeTransportServer(
        endpoint, product_version="test", stop=stop, profiles=profiles, boot_id=boot
    )
    owner = NativeRuntimeFixtureOwner(endpoint, stop, timeout=20)
    pool = ThreadPoolExecutor(max_workers=1)
    owner.executor, owner.server = pool, server
    owner.running = pool.submit(server.serve)
    runtime = _Runtime(root, namespace, profiles, verifier)
    try:
        assert server.ready.wait(3)
        yield runtime
    finally:
        try:
            for desktop in runtime.desktops:
                desktop.end()
        finally:
            asyncio.run(
                close_async_resources(
                    owner, task_name="application-attach-runtime-close", primary_error=sys.exception()
                )
            )


@contextmanager
def _served(root: Path, *, descriptor: bool = True) -> Generator[_Runtime]:
    if sys.platform == "win32":
        with _serving(root, WindowsEndpoint(storage_root=root), "", descriptor=descriptor) as served:
            yield served
        return
    with tempfile.TemporaryDirectory(prefix="s-", dir=runtime_namespace_base()) as folder:
        namespace = Path(folder) / "ipc"
        endpoint = PosixEndpoint(storage_root=root, namespace=namespace)
        with _serving(root, endpoint, str(namespace), descriptor=descriptor) as served:
            yield served


@pytest.fixture
def runtime(tmp_path: Path) -> Generator[_Runtime]:
    with _served(tmp_path) as served:
        yield served


def _arguments_with_role(pid: int) -> Callable[[int, str], tuple[str, ...]]:
    """Read every process's arguments for real, except that ``pid`` was started as a role of the image."""
    read = service_verification.native_process_arguments
    return lambda process, owner: _ROLE if process == pid else read(process, owner)


def _until(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + _ANSWER_SECONDS
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    return condition()


def test_the_desktop_window_attaches_with_no_session_and_its_process_is_held(runtime: _Runtime) -> None:
    desktop = runtime.desktop()
    attached = desktop.ask("attach")
    connection_id = UUID(str(attached["attached"]))

    attachment = runtime.profiles.application_attachment(connection_id)
    assert attachment is not None
    assert attachment.identity.pid == desktop.pid
    assert attachment.identity == native_process_identity(desktop.pid, owner_id())
    assert attachment.live()
    # The attach grants no session, no profile and no sign-in.
    assert connection_id not in runtime.profiles._connections

    desktop.end()
    # The process is gone: the identity held for it reads not live, and its connection's attach has ended.
    assert not attachment.live()
    assert _until(lambda: runtime.profiles.application_attachment(connection_id) is None)


def test_the_attach_ends_when_its_connection_closes_and_a_new_connection_attaches_again(runtime: _Runtime) -> None:
    desktop = runtime.desktop()
    first = UUID(str(desktop.ask("attach")["attached"]))
    assert desktop.ask("close") == {"closed": True}
    assert _until(lambda: runtime.profiles.application_attachment(first) is None)

    second = UUID(str(desktop.ask("attach")["attached"]))
    assert second != first
    attachment = runtime.profiles.application_attachment(second)
    assert attachment is not None and attachment.live()


def test_a_second_attach_on_the_same_connection_is_refused_and_ends_it(
    runtime: _Runtime, caplog: pytest.LogCaptureFixture
) -> None:
    desktop = runtime.desktop()
    first = UUID(str(desktop.ask("attach")["attached"]))
    with caplog.at_level("INFO", logger="cadrumo_runtime.adapters.server_connection_handling"):
        # The peer reads the refusal as its connection ending; the runtime names the check.
        assert desktop.ask("attach") == {"refused": RefusalCode.CONNECTION_CLOSED.value}
        assert _until(lambda: _checks(caplog) == ["application_attach_repeated"])
    assert _until(lambda: runtime.profiles.application_attachment(first) is None)


def test_an_image_the_package_does_not_name_as_its_desktop_does_not_attach(
    runtime: _Runtime, caplog: pytest.LogCaptureFixture
) -> None:
    desktop = runtime.desktop()
    runtime.verifier.image = str(Path(runtime.verifier.image).with_name("not-the-desktop"))
    with caplog.at_level("INFO", logger="cadrumo_runtime.adapters.server_connection_handling"):
        assert desktop.ask("attach") == {"refused": RefusalCode.CONNECTION_CLOSED.value}
        assert _until(lambda: _checks(caplog) == ["application_attach_unverified"])
    assert runtime.profiles._application_attaches == {}


def test_the_desktop_image_started_as_a_role_does_not_attach(
    runtime: _Runtime, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    desktop = runtime.desktop()
    monkeypatch.setattr(service_verification, "native_process_arguments", _arguments_with_role(desktop.pid))
    with caplog.at_level("INFO", logger="cadrumo_runtime.adapters.server_connection_handling"):
        assert desktop.ask("attach") == {"refused": RefusalCode.CONNECTION_CLOSED.value}
        assert _until(lambda: _checks(caplog) == ["application_attach_unverified"])
    # The same process, started as the window, attaches.
    monkeypatch.undo()
    assert "attached" in desktop.ask("attach")


def test_a_process_this_runtime_started_does_not_attach(runtime: _Runtime, caplog: pytest.LogCaptureFixture) -> None:
    # Started directly, the desktop process descends from this runtime, as the runtime's own children do.
    desktop = _start_peer("desktop", str(runtime.root), runtime.namespace, "test")
    runtime.desktops.append(desktop)
    with caplog.at_level("INFO", logger="cadrumo_runtime.adapters.server_connection_handling"):
        assert desktop.ask("attach") == {"refused": RefusalCode.CONNECTION_CLOSED.value}
        assert _until(lambda: _checks(caplog) == ["application_attach_unverified"])
    desktop.end()


def test_with_no_desktop_descriptor_the_attach_is_refused(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # The development form of the attach is not offered: a package without the desktop descriptor attaches nothing.
    with _served(tmp_path, descriptor=False) as runtime:
        desktop = runtime.desktop()
        with caplog.at_level("INFO", logger="cadrumo_runtime.adapters.server_connection_handling"):
            assert desktop.ask("attach") == {"refused": RefusalCode.CONNECTION_CLOSED.value}
            assert _until(lambda: _checks(caplog) == ["application_attach_descriptor_absent"])
        assert runtime.profiles._application_attaches == {}


@contextmanager
def _profile_runtime(tmp_path: Path) -> Generator[tuple[_Runtime, UUID]]:
    """A runtime over two real encrypted profiles, signed in to by the person's password."""
    with worker_profiles(tmp_path) as (root, targets):
        endpoint = WindowsEndpoint(storage_root=root)
        installation(storage_root=root, os_owner_id=owner_id(), storage_identity=endpoint.storage_identity)
        with _serving(root, endpoint, "", capture_login=lambda _channel: LoginObservation(owner_id())) as served:
            served.profiles.prepare_registry()
            yield served, targets[0][0].binding.profile_id


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
@pytest.mark.usefixtures("authority_operation")
def test_a_hold_child_of_the_desktop_image_is_refused_the_desktop_only_act(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _profile_runtime(tmp_path) as (runtime, profile):
        desktop = runtime.desktop()
        # Every process but the desktop window itself was started as a role of the image, as the hold child is.
        read = service_verification.native_process_arguments
        monkeypatch.setattr(
            service_verification,
            "native_process_arguments",
            lambda process, owner: read(process, owner) if process == desktop.pid else _ROLE,
        )
        hold = desktop.ask(f"hold {profile} {SEDE_VIEW_DEFINITION_ID}", PROFILE_INPUT, seconds=_LOGIN_SECONDS)
        assert hold == {"hold_pid": hold["hold_pid"], "refusal": AccessDenialCode.PERSON_ACT_REQUIRED.value}
        # The window itself, signing in on its own connection, is the desktop application and is served.
        window = desktop.ask(f"login {profile} {SEDE_VIEW_DEFINITION_ID}", PROFILE_INPUT, seconds=_LOGIN_SECONDS)
        assert window == {"described": SEDE_VIEW_DEFINITION_ID}


@pytest.mark.windows_only
@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers")
@pytest.mark.usefixtures("authority_operation")
def test_an_attach_on_a_connection_that_holds_a_profile_login_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with _profile_runtime(tmp_path) as (runtime, profile):
        desktop = runtime.desktop()
        signed_in = desktop.ask(f"login {profile} {SEDE_VIEW_DEFINITION_ID}", PROFILE_INPUT, seconds=_LOGIN_SECONDS)
        assert signed_in == {"described": SEDE_VIEW_DEFINITION_ID}
        with caplog.at_level("INFO", logger="cadrumo_runtime.adapters.server_connection_handling"):
            assert desktop.ask("attach") == {"refused": RefusalCode.CONNECTION_CLOSED.value}
            assert _until(lambda: _checks(caplog) == ["application_attach_after_login"])
        assert runtime.profiles._application_attaches == {}


def _checks(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        str(vars(record)["refusal_check"])
        for record in caplog.records
        if vars(record).get("reason") == RefusalCode.PEER_UNTRUSTED.value
        or vars(record).get("reason") == RefusalCode.INVALID_FRAME.value
    ]
