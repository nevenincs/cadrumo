"""Correlated runtime exchanges and success-only native channel cleanup."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Event, Lock, RLock, Thread
from uuid import UUID

from pydantic import BaseModel

from cadrumo.core.logging import get_logger

from ..contracts.access_management import SessionInventoryTransfer
from ..contracts.contracts import ByteChannel, RefusalCode, RefusalError, ServerHello
from ..contracts.deadline_budget import DEFAULT_TIMEOUT_POLICY, remaining_budget
from ..contracts.operation_access import OperationContractsTransfer, OperationSecret, OperationSecretInput
from ..contracts.profile_access import AccessRefusal, ProfileStatusTransfer, Reply, SecretReady
from ..contracts.session_events import CONNECTION_EVENT_TYPES, ConnectionEvent, LifecycleNotice
from .frame_io import (
    SecretBearingRequest,
    read_operation_contracts,
    read_profile_status,
    read_reply_or_event,
    read_session_inventory,
    write_document,
    write_secret,
)
from .native_wake import NativeWake
from .protected_frames import write_protected_document
from .transport_cleanup import TransportCleanup, close_transport_after_failure


class VerifiedTransport:
    """Correlated runtime exchanges and success-only native channel cleanup."""

    _channel: ByteChannel
    _exchange_lock: RLock
    _closed: bool
    _channel_closed: bool
    _connection_id: UUID | None
    _lifecycle_notices: bool
    hello: ServerHello

    def subscribe_session_events(
        self, receive: Callable[[ConnectionEvent], None], *, disconnected: Callable[[], None] | None = None
    ) -> Callable[[], None]:
        """Observe this connection without giving a second thread concurrent read authority."""
        with self._claimed():
            if self._closed:
                raise RefusalError(RefusalCode.CONNECTION_CLOSED)
            self._event_receivers.append(receive)
            if self._retained_notice is not None:
                receive(self._retained_notice)
            if disconnected is not None:
                self._disconnect_receivers.append(disconnected)
            if self._event_reader is None:
                with self._claims_guard:
                    self._idle_wake = NativeWake()
                self._event_reader = Thread(target=self._read_idle_events, name="runtime-session-events", daemon=True)
                self._event_reader.start()

        def unsubscribe() -> None:
            with self._claimed():
                if receive in self._event_receivers:
                    self._event_receivers.remove(receive)
                if disconnected is not None and disconnected in self._disconnect_receivers:
                    self._disconnect_receivers.remove(disconnected)

        return unsubscribe

    def _initialize_session_events(self) -> None:
        self._channel_close_guard = RLock()
        self._event_receivers: list[Callable[[ConnectionEvent], None]] = []
        self._disconnect_receivers: list[Callable[[], None]] = []
        self._event_reader: Thread | None = None
        self._retained_notice: LifecycleNotice | None = None
        # The idle event reader holds the exchange while it waits for input;
        # anyone else claims it first, which wakes that wait (see _claim).
        self._claims_guard = Lock()
        self._claims = 0
        self._unclaimed = Event()
        self._unclaimed.set()
        self._idle_wake: NativeWake | None = None

    def _claim(self, timeout: float = -1) -> bool:
        """Acquire the exchange, first waking an idle event wait that holds it."""
        with self._claims_guard:
            self._claims += 1
            self._unclaimed.clear()
            if self._idle_wake is not None:
                self._idle_wake.set()
        try:
            return self._exchange_lock.acquire(timeout=timeout)
        finally:
            with self._claims_guard:
                self._claims -= 1
                if not self._claims:
                    self._unclaimed.set()

    @contextmanager
    def _claimed(self) -> Generator[None]:
        self._claim()
        try:
            yield
        finally:
            self._exchange_lock.release()

    def _receive_event(self, event: ConnectionEvent) -> None:
        if isinstance(event, LifecycleNotice) and not self._lifecycle_notices:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        if event.runtime_boot_id != self.hello.boot_id or (
            self._connection_id is not None and event.connection_id != self._connection_id
        ):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        self._connection_id = event.connection_id
        if isinstance(event, LifecycleNotice):
            self._retained_notice = event
        for receive in tuple(self._event_receivers):
            receive(event)

    def _read_idle_events(self) -> None:
        """Between exchanges, block on input and the claim wake together; nothing runs on a timer."""
        wake = self._idle_wake
        try:
            while wake is not None:
                # A claimant is about to take the exchange: let it go first.
                self._unclaimed.wait()
                with self._exchange_lock:
                    if self._closed:
                        return
                    with self._claims_guard:
                        if self._claims:
                            continue
                        wake.clear()
                    try:
                        if not self._channel.wait_readable(wake):
                            continue
                        # Idle readiness itself has no clock. Once a peer
                        # starts a frame, only last-resort stalled-I/O
                        # containment can end that bounded transfer.
                        received = read_reply_or_event(
                            self._channel, Reply, deadline=DEFAULT_TIMEOUT_POLICY.deadline().instant
                        )
                        if not isinstance(received, CONNECTION_EVENT_TYPES):
                            raise RefusalError(RefusalCode.INVALID_FRAME)
                        self._receive_event(received)
                    except BaseException as error:
                        if isinstance(error, RefusalError) and error.reason is RefusalCode.TIMEOUT:
                            error.reason = RefusalCode.TIMEOUT
                            error.args = (error.reason.value,)
                        self._close_after_failure(error)
                        return
        finally:
            with self._claims_guard:
                self._idle_wake = None
            # Explicit close and failed exchanges also end this reader. Notify
            # from its single exit, outside the exchange lock, on every path.
            self._notify_disconnected()

    def _notify_disconnected(self) -> None:
        with self._exchange_lock:
            receivers = tuple(self._disconnect_receivers)
            self._disconnect_receivers.clear()
        for disconnected in receivers:
            try:
                disconnected()
            except Exception as error:
                get_logger(__name__).warning("disconnect callback failed error_type=%s", type(error).__name__)

    def _close_after_failure(self, error: BaseException) -> None:
        retained = error.__dict__.get("_transport_cleanup")
        if isinstance(retained, TransportCleanup) and retained.resource is self._channel:
            # An inner frame failure already attempted this native release.
            # Fence exchanges now, and let its retained owner retry through
            # the connection's success-only channel-close bookkeeping.
            self._closed = True
            with self._channel_close_guard:
                self._channel_closed = self._channel_closed or retained.released
                retained.resource = self
            return
        close_transport_after_failure(self, error)

    @contextmanager
    def _exchange(self, *, deadline: float, secret: bytearray | None = None) -> Generator[None]:
        """Include queueing in the total budget without closing another caller's exchange."""
        try:
            remaining = remaining_budget(deadline)
            if not self._claim(timeout=remaining):
                raise RefusalError(RefusalCode.TIMEOUT)
            try:
                yield
            finally:
                self._exchange_lock.release()
        finally:
            if secret is not None:
                secret[:] = bytes(len(secret))

    @contextmanager
    def held_exchange(
        self, request: BaseModel, request_id: UUID, *, deadline: float, secret: bytearray | None = None
    ) -> Generator[HeldExchange]:
        """Send ``request`` and hold its exchange until every frame that answers it is read.

        A request answered in steps, with a secret frame or a transfer between
        them, runs here: no other request interleaves, a failed frame closes
        the connection as it does for any exchange, and ``secret`` is wiped on
        every path.

        Args:
            request: The credential-free document that opens the exchange.
            request_id: The identity every reply to it must carry.
            deadline: The bound on the whole exchange, queueing included.
            secret: A secret buffer the exchange will consume, wiped when it ends.
        """
        with self._exchange(deadline=deadline, secret=secret):
            try:
                if self._closed:
                    raise RefusalError(RefusalCode.CONNECTION_CLOSED)
                write_document(self._channel, request, deadline=deadline)
                yield HeldExchange(self, request_id, deadline=deadline)
            except BaseException as error:
                self._close_after_failure(error)
                raise

    @property
    def connection_id(self) -> UUID | None:
        """Return the last verified non-bearer connection identity, if any."""
        with self._claimed():
            return self._connection_id

    @property
    def closed(self) -> bool:
        """Whether exchanges have stopped, by request or after a failed exchange.

        Read without claiming the exchange, so a caller can tell a refusal that
        left the connection open from one that ended it while another exchange
        is still in flight.
        """
        return self._closed

    def send_secret(self, secret: bytearray, *, deadline: float) -> None:
        """Consume a one-shot secret buffer after peer and cohort verification."""
        with self._exchange(deadline=deadline, secret=secret):
            try:
                if self._closed:
                    raise RefusalError(RefusalCode.CONNECTION_CLOSED)
                write_secret(self._channel, secret, deadline=deadline)
            except BaseException as error:
                self._close_after_failure(error)
                raise
            finally:
                secret[:] = bytes(len(secret))

    def _reply(self, request_id: UUID, *, deadline: float) -> Reply:
        if self._closed:
            raise RefusalError(RefusalCode.CONNECTION_CLOSED)
        while True:
            result = read_reply_or_event(self._channel, Reply, deadline=deadline)
            if not isinstance(result, CONNECTION_EVENT_TYPES):
                break
            self._receive_event(result)
        self._verify_reply(request_id, result.root.request_id, result.root.runtime_boot_id, result.root.connection_id)
        if isinstance(result.root, ProfileStatusTransfer):
            result = Reply(read_profile_status(self._channel, result.root, deadline=deadline))
        elif isinstance(result.root, SessionInventoryTransfer):
            result = Reply(read_session_inventory(self._channel, result.root, deadline=deadline))
        elif isinstance(result.root, OperationContractsTransfer):
            result = Reply(read_operation_contracts(self._channel, result.root, deadline=deadline))
        return result

    def _request_reply[ReplyT](
        self,
        request: BaseModel,
        request_id: UUID,
        accepted: tuple[type[ReplyT], ...],
        *,
        deadline: float,
        admits: Callable[[ReplyT], bool] | None = None,
    ) -> ReplyT:
        """Exchange one credential-free document for a reply of an accepted type that ``admits`` passes.

        A reply of another type, or one ``admits`` refuses, is an invalid frame; any failure closes the
        connection.
        """
        with self._exchange(deadline=deadline):
            try:
                if self._closed:
                    raise RefusalError(RefusalCode.CONNECTION_CLOSED)
                write_document(self._channel, request, deadline=deadline)
                reply = self._reply(request_id, deadline=deadline).root
                if not isinstance(reply, accepted) or (admits is not None and not admits(reply)):
                    raise RefusalError(RefusalCode.INVALID_FRAME)
                return reply
            except BaseException as error:
                self._close_after_failure(error)
                raise

    def _verify_reply(self, expected: UUID, received: UUID, boot: UUID, connection: UUID) -> None:
        if (
            expected != received
            or boot != self.hello.boot_id
            or (self._connection_id is not None and self._connection_id != connection)
        ):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        self._connection_id = connection

    def _deliver_secret(
        self, request: SecretBearingRequest, secret: OperationSecretInput, *, deadline: float
    ) -> tuple[SecretReady, Reply] | AccessRefusal:
        """Send one request, then its secret only after the peer's correlated readiness.

        A refusal before readiness is returned without consuming the secret.
        Otherwise the readiness document and the peer's final reply come back.
        """
        document = isinstance(request, OperationSecret) and request.requirement.takes_protected_document
        if not isinstance(secret, bytearray) and not document:
            raise RefusalError(RefusalCode.INVALID_FRAME)
        write_document(self._channel, request, deadline=deadline)
        ready = self._reply(request.request_id, deadline=deadline).root
        if isinstance(ready, AccessRefusal):
            return ready
        if not isinstance(ready, SecretReady):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        if not isinstance(secret, bytearray):
            write_protected_document(self._channel, secret(), deadline=deadline)
        elif document:
            write_protected_document(self._channel, secret, deadline=deadline)
        else:
            self.send_secret(secret, deadline=deadline)
        return ready, self._reply(request.request_id, deadline=deadline)

    def close(self) -> None:
        """Stop exchanges immediately and retry failed owned channel cleanup."""
        self._closed = True
        # Native close cancels pending I/O; it must not await the exchange it wakes.
        with self._channel_close_guard:
            if not self._channel_closed:
                self._channel.close()
                self._channel_closed = True


class HeldExchange:
    """The frames of one request, for as long as its connection's exchange is held for it."""

    def __init__(self, transport: VerifiedTransport, request_id: UUID, *, deadline: float) -> None:
        """Bind the held exchange to the request it answers and to its bound."""
        self._transport = transport
        self._request_id = request_id
        self._deadline = deadline

    @property
    def channel(self) -> ByteChannel:
        """Return the held channel, for the frames a reply announces."""
        return self._transport._channel

    def reply(self) -> Reply:
        """Read the next reply to this exchange's request, verified against its coordinates."""
        return self._transport._reply(self._request_id, deadline=self._deadline)

    def send_secret(self, secret: bytearray) -> None:
        """Send one secret frame the peer is ready for; the buffer is consumed and wiped."""
        self._transport.send_secret(secret, deadline=self._deadline)
