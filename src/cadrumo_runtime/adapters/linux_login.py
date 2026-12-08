"""PIDFD-bound login capture and fresh lifetime observations."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import LoginEligibility, OsLoginContext
from cadrumo_client.contracts.access_vocabulary import Availability
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.contracts.login import LoginInventory
from cadrumo_client.transport.posix import posix_owner_uid

from . import linux_login_models, linux_logind_bus, linux_logind_native


@dataclass(frozen=True)
class LinuxLoginBinding:
    """Immutable native login incarnation; no originating process is retained."""

    os_owner_id: str
    boot_id: UUID
    session_id: str
    created_monotonic_usec: int

    @property
    def login_id(self) -> str:
        """Identify one boot, native session generation, and Unix owner."""
        return f"linux:{self.boot_id}:{self.session_id}:{self.created_monotonic_usec}:{self.os_owner_id}"

    @property
    def logout_pushed(self) -> bool:
        """No session notification reaches the runtime here, so logout is observed on an interval."""
        return False

    def observe(self, *, credential_facilities: Availability) -> OsLoginContext:
        """Read this same login again, independently of the peer process lifetime."""
        return observe_linux_login(self, credential_facilities=credential_facilities)


def capture_linux_login(pidfd: int, *, expected_owner: str) -> LinuxLoginBinding:
    """Borrow a kernel-bound peer PIDFD and fence its session around the snapshot."""
    if sys.platform != "linux":
        raise linux_login_models.unavailable()
    try:
        linux_logind_native.ensure_pidfd_alive(pidfd)
        native = linux_logind_native.NativeLogin()
        boot = linux_logind_native.boot_id()
        session_id, observation = _capture_login_snapshot(native, pidfd, expected_owner, boot)
        linux_logind_native.ensure_pidfd_alive(pidfd)
        return LinuxLoginBinding(expected_owner, boot, session_id, observation.created_monotonic_usec)
    except (OSError, AttributeError, ValueError, TypeError, OverflowError):
        raise linux_login_models.unavailable() from None


def _capture_login_snapshot(
    native: linux_logind_native.NativeLogin, pidfd: int, expected_owner: str, boot: UUID
) -> tuple[str, linux_login_models.LinuxSessionObservation]:
    session_id, uid = native.peer_session(pidfd)
    if str(uid) != expected_owner:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    observation = native.session(session_id)
    if observation.uid != uid or observation.state not in ("online", "active"):
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    if native.peer_session(pidfd) != (session_id, uid) or linux_logind_native.boot_id() != boot:
        raise RefusalError(RefusalCode.PEER_UNTRUSTED)
    return session_id, observation


def observe_linux_login(binding: LinuxLoginBinding, *, credential_facilities: Availability) -> OsLoginContext:
    """Observe the exact logind session; a valid session is eligible, as on Windows.

    A screen lock is not observed. Credential readiness remains independent of
    the desktop.
    """
    try:
        valid = _current_login_is_valid(binding)
        return OsLoginContext(
            login_id=binding.login_id,
            os_owner_id=binding.os_owner_id,
            active=valid,
            unattended=LoginEligibility.ELIGIBLE if valid else LoginEligibility.INELIGIBLE,
            credential_facilities=credential_facilities,
        )
    except (RefusalError, OSError, AttributeError, ValueError, TypeError, OverflowError):
        return OsLoginContext(
            login_id=binding.login_id,
            os_owner_id=binding.os_owner_id,
            active=False,
            unattended=LoginEligibility.UNKNOWN,
            credential_facilities=credential_facilities,
        )


def _current_login_is_valid(binding: LinuxLoginBinding) -> bool:
    if linux_logind_native.boot_id() != binding.boot_id:
        return False
    observation = linux_logind_native.NativeLogin().session(binding.session_id)
    return (
        observation.session_id == binding.session_id
        and str(observation.uid) == binding.os_owner_id
        and observation.created_monotonic_usec == binding.created_monotonic_usec
        and observation.state in ("online", "active")
        and linux_logind_native.boot_id() == binding.boot_id
    )


def linux_login_inventory(*, expected_owner: str) -> LoginInventory:
    """Enumerate trusted owner desktops; incomplete absence never proves logout.

    One aggregate bus deadline covers the enumeration. Local filesystem/native
    operations remain subject to their existing limits.
    """
    unknown = LoginInventory((), False)
    if sys.platform != "linux":
        return unknown
    try:
        uid = posix_owner_uid()
        if expected_owner != str(uid):
            return unknown
        deadline = time.monotonic() + linux_logind_bus.BUS_TIMEOUT_SECONDS
        boot = linux_logind_native.boot_id()
        native = linux_logind_native.NativeLogin()
        with linux_logind_bus.SessionBus(native.library, deadline=deadline) as bus:
            owner = _trusted_logind_bus_owner(bus)
            if owner is None:
                return unknown
            before = bus.sessions(owner)
            logins, complete = _observe_inventory_sessions(bus, owner, before, uid, expected_owner, boot)
            if not _inventory_snapshot_is_stable(bus, owner, before, boot):
                return unknown
            bus.remaining_usec()
            return LoginInventory(tuple(logins), complete)
    except (RefusalError, OSError, AttributeError, ValueError, TypeError, OverflowError):
        return unknown


def _trusted_logind_bus_owner(bus: linux_logind_bus.SessionBus) -> bytes | None:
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
    return owner


def _observe_inventory_sessions(
    bus: linux_logind_bus.SessionBus,
    owner: bytes,
    rows: tuple[linux_login_models.SessionReference, ...],
    uid: int,
    expected_owner: str,
    boot: UUID,
) -> tuple[list[LinuxLoginBinding], bool]:
    logins: list[LinuxLoginBinding] = []
    complete = True
    for row in rows:
        bus.remaining_usec()
        if row.uid != uid:
            continue
        try:
            login, row_complete = _observe_inventory_row(bus, owner, row, uid, expected_owner, boot)
            complete = complete and row_complete
            if login is not None:
                logins.append(login)
        except (RefusalError, OSError, AttributeError, ValueError, TypeError, OverflowError):
            complete = False
    return logins, complete


def _inventory_snapshot_is_stable(
    bus: linux_logind_bus.SessionBus, owner: bytes, before: tuple[linux_login_models.SessionReference, ...], boot: UUID
) -> bool:
    return bus.sessions(owner) == before and bus.login_owner() == owner and linux_logind_native.boot_id() == boot


def _observe_inventory_row(
    bus: linux_logind_bus.SessionBus,
    owner: bytes,
    row: linux_login_models.SessionReference,
    uid: int,
    expected_owner: str,
    boot: UUID,
) -> tuple[LinuxLoginBinding | None, bool]:
    first = bus.session_record(owner, row.session_id, expected_path=row.object_path)
    if first.uid != uid:
        raise linux_login_models.unavailable()
    if first.known_ineligible:
        stable = bus.session_record(owner, row.session_id, expected_path=row.object_path) == first
        return None, stable
    observation = first.desktop()
    if observation.state not in ("online", "active"):
        raise linux_login_models.unavailable()
    if bus.session_record(owner, row.session_id, expected_path=row.object_path) != first:
        raise linux_login_models.unavailable()
    bus.remaining_usec()
    return LinuxLoginBinding(expected_owner, boot, row.session_id, first.created_monotonic_usec), True
