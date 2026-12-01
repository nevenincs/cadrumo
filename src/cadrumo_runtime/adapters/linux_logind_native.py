"""Native PIDFD-bound Linux login identity."""

from __future__ import annotations

import ctypes
import errno
import os
import select
import sys
from uuid import UUID

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.posix import posix_owner_uid

from . import linux_login_models, linux_logind_bus
from .linux_login_models import SESSION_ID, unavailable
from .linux_session_binding import (
    BindingFacts,
    BindingRefusal,
    ScopeKind,
    SessionBindingRefusedError,
    SessionFacts,
    bind_session,
)


def boot_id() -> UUID:
    """Read the kernel boot id from procfs, refusing malformed content."""
    with open("/proc/sys/kernel/random/boot_id", "rb") as source:
        value = source.read(38)
    if len(value) != 37 or value[-1:] != b"\n":
        raise unavailable()
    identity = UUID(value[:-1].decode("ascii"))
    if identity.int == 0 or str(identity).encode("ascii") != value[:-1]:
        raise unavailable()
    return identity


def ensure_pidfd_alive(pidfd: int) -> None:
    """Require a non-inheritable pidfd whose process has not yet exited."""
    if sys.platform == "linux":
        if type(pidfd) is not int or pidfd < 0 or os.get_inheritable(pidfd):
            raise unavailable()
        poller = select.poll()
        poller.register(pidfd, select.POLLIN | select.POLLHUP | select.POLLERR)
        if poller.poll(0):
            raise unavailable()
        return
    raise unavailable()


class NativeLogin:
    """Fixed native APIs; PID/peer sd-login functions are never used for authority."""

    library: ctypes.CDLL
    libc: ctypes.CDLL

    def __init__(self) -> None:
        """Load the systemd and libc libraries and declare their native signatures."""
        if sys.platform != "linux":
            raise unavailable()
        self.library = ctypes.CDLL("libsystemd.so.0")
        self.libc = ctypes.CDLL("libc.so.6")
        self.libc.free.argtypes = (ctypes.c_void_p,)
        self.libc.free.restype = None
        pointer = ctypes.c_void_p
        output = ctypes.POINTER(pointer)
        signatures = {
            "sd_pidfd_get_session": ((ctypes.c_int, output), ctypes.c_int),
            "sd_pidfd_get_owner_uid": ((ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)), ctypes.c_int),
            "sd_pidfd_get_unit": ((ctypes.c_int, output), ctypes.c_int),
            "sd_pidfd_get_user_unit": ((ctypes.c_int, output), ctypes.c_int),
            "sd_bus_new": ((output,), ctypes.c_int),
            "sd_bus_set_fd": ((pointer, ctypes.c_int, ctypes.c_int), ctypes.c_int),
            "sd_bus_set_bus_client": ((pointer, ctypes.c_int), ctypes.c_int),
            "sd_bus_set_method_call_timeout": ((pointer, ctypes.c_uint64), ctypes.c_int),
            "sd_bus_start": ((pointer,), ctypes.c_int),
            "sd_bus_is_ready": ((pointer,), ctypes.c_int),
            "sd_bus_process": ((pointer, output), ctypes.c_int),
            "sd_bus_wait": ((pointer, ctypes.c_uint64), ctypes.c_int),
            "sd_bus_close_unref": ((pointer,), pointer),
            "sd_bus_message_new_method_call": (
                (pointer, output, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p),
                ctypes.c_int,
            ),
            "sd_bus_message_set_auto_start": ((pointer, ctypes.c_int), ctypes.c_int),
            "sd_bus_message_set_allow_interactive_authorization": ((pointer, ctypes.c_int), ctypes.c_int),
            "sd_bus_message_append_basic": ((pointer, ctypes.c_char, pointer), ctypes.c_int),
            "sd_bus_call": ((pointer, pointer, ctypes.c_uint64, pointer, output), ctypes.c_int),
            "sd_bus_message_unref": ((pointer,), pointer),
            "sd_bus_message_get_sender": ((pointer,), ctypes.c_char_p),
            "sd_bus_message_read_basic": ((pointer, ctypes.c_char, pointer), ctypes.c_int),
            "sd_bus_message_enter_container": ((pointer, ctypes.c_char, ctypes.c_char_p), ctypes.c_int),
            "sd_bus_message_exit_container": ((pointer,), ctypes.c_int),
            "sd_bus_message_at_end": ((pointer, ctypes.c_int), ctypes.c_int),
            "sd_bus_message_skip": ((pointer, ctypes.c_char_p), ctypes.c_int),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.library, name)
            function.argtypes = arguments
            function.restype = result

    def peer_session(self, pidfd: int) -> tuple[str, int]:
        """Return the login session and user id the process behind a pidfd is bound to.

        The facts are read around the held pidfd and decided by the shared binding rule,
        the one the manager applies too; each call reads them again.
        """
        facts = self.binding_facts(pidfd, expected_uid=posix_owner_uid())
        try:
            binding = bind_session(facts)
        except SessionBindingRefusedError as refused:
            code = (
                RefusalCode.PEER_UNTRUSTED
                if refused.reason is BindingRefusal.OWNER_MISMATCH
                else RefusalCode.UNAVAILABLE
            )
            raise RefusalError(code, check=f"linux_session_{refused.reason.value}") from None
        if not SESSION_ID.fullmatch(binding.session_id):
            raise unavailable()
        return binding.session_id, facts.owner_uid

    def binding_facts(self, pidfd: int, *, expected_uid: int) -> BindingFacts:
        """Read every native fact the binding rule decides on, while the pidfd is held."""
        boot_before = _boot_text()
        uid = ctypes.c_uint32()
        linux_logind_bus.check(self.library.sd_pidfd_get_owner_uid(pidfd, ctypes.byref(uid)))
        if uid.value == 0xFFFFFFFF:
            raise unavailable()
        owner_uid = uid.value
        result, scope_session = self._pidfd_text("sd_pidfd_get_session", pidfd)
        if result >= 0 and scope_session is not None:
            scope = ScopeKind.SESSION
        elif result == -errno.ENODATA:
            scope = ScopeKind.NO_SESSION
        else:
            scope = ScopeKind.FAILED
        system_unit = user_unit = None
        sessions: tuple[SessionFacts, ...] | None = None
        if scope is ScopeKind.NO_SESSION:
            system_unit = self._pidfd_text("sd_pidfd_get_unit", pidfd)[1]
            user_unit = self._pidfd_text("sd_pidfd_get_user_unit", pidfd)[1]
            sessions = self._sessions_of(owner_uid)
        ensure_pidfd_alive(pidfd)
        return BindingFacts(
            expected_uid=expected_uid,
            owner_uid=owner_uid,
            scope=scope,
            scope_session=scope_session,
            system_unit=system_unit,
            user_unit=user_unit,
            sessions=sessions,
            boot_before=boot_before,
            boot_after=_boot_text(),
        )

    def _pidfd_text(self, name: str, pidfd: int) -> tuple[int, str | None]:
        """Call one pidfd text query; the text is None unless it is short printable ASCII."""
        value = ctypes.c_void_p()
        try:
            result = int(getattr(self.library, name)(pidfd, ctypes.byref(value)))
            if result < 0 or value.value is None or value.value == 0:
                return result, None
            raw = ctypes.cast(value, ctypes.c_char_p).value
            if raw is None or not 0 < len(raw) <= 256 or not raw.isascii() or not raw.decode("ascii").isprintable():
                return -errno.EINVAL, None
            return result, raw.decode("ascii")
        finally:
            if value.value is not None and value.value != 0:
                self.libc.free(value)

    def _sessions_of(self, uid: int) -> tuple[SessionFacts, ...] | None:
        """Every session the login service lists for ``uid``, or None when any is unreadable."""
        try:
            with linux_logind_bus.SessionBus(self.library) as bus:
                owner = bus.login_owner()
                with bus.call(
                    linux_logind_bus.BUS_DESTINATION,
                    linux_logind_bus.BUS_PATH,
                    linux_logind_bus.BUS_DESTINATION,
                    b"GetConnectionUnixUser",
                    owner,
                ) as reply:
                    if bus.read_integer(reply, b"u") != 0:
                        return None
                    bus.require_end(reply)
                listed = bus.sessions(owner)
                facts: list[SessionFacts] = []
                for row in listed:
                    if row.uid != uid:
                        continue
                    record = bus.session_record(owner, row.session_id, expected_path=row.object_path)
                    facts.append(
                        SessionFacts(
                            record.session_id,
                            record.uid,
                            record.session_class,
                            record.session_type,
                            record.remote,
                            record.state,
                        )
                    )
                if bus.sessions(owner) != listed or bus.login_owner() != owner:
                    return None
                bus.remaining_usec()
                return tuple(facts)
        except (RefusalError, OSError, AttributeError, ValueError, TypeError, OverflowError):
            return None

    def session(self, session_id: str) -> linux_login_models.LinuxSessionObservation:
        """Observe a logind session by id through the login service over the bus."""
        if not SESSION_ID.fullmatch(session_id):
            raise unavailable()
        with linux_logind_bus.SessionBus(self.library) as bus:
            owner = bus.login_owner()
            with bus.call(
                linux_logind_bus.BUS_DESTINATION,
                linux_logind_bus.BUS_PATH,
                linux_logind_bus.BUS_DESTINATION,
                b"GetConnectionUnixUser",
                owner,
            ) as reply:
                if bus.read_integer(reply, b"u") != 0:
                    raise unavailable()
                bus.require_end(reply)
            observation = bus.session_record(owner, session_id).desktop()
            if bus.login_owner() != owner or observation.session_id != session_id:
                raise unavailable()
            bus.remaining_usec()
            return observation


def _boot_text() -> str:
    """The boot id as text, or empty when it cannot be read."""
    try:
        return str(boot_id())
    except (RefusalError, OSError, ValueError):
        return ""
