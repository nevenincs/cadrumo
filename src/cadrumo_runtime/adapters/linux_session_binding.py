"""The one rule that binds a Linux process to a login session.

A process whose cgroup lies in a logind session scope keeps that session. A process of the
systemd user manager, where desktops place applications and autostart entries, has no
session of its own: it binds to its uid's single active local graphical session, and only
while every fact agrees. The facts are native observations gathered around a held pidfd;
no environment value is one of them. The manager applies the same rule to the same facts.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ScopeKind(StrEnum):
    """What the native session lookup of the process returned."""

    SESSION = "session"
    NO_SESSION = "no_session"
    FAILED = "failed"


class BindingRefusal(StrEnum):
    """Why a process is not bound to a login session."""

    OWNER_MISMATCH = "owner_mismatch"
    LOOKUP_FAILED = "lookup_failed"
    OUTSIDE_USER_MANAGER = "outside_user_manager"
    NO_GRAPHICAL_SESSION = "no_graphical_session"
    SEVERAL_GRAPHICAL_SESSIONS = "several_graphical_sessions"
    GRAPHICAL_SESSION_INACTIVE = "graphical_session_inactive"
    BOOT_CHANGED = "boot_changed"


class BindingVia(StrEnum):
    """How the process reached its session."""

    SCOPE = "scope"
    USER_MANAGER = "user_manager"


@dataclass(frozen=True)
class SessionFacts:
    """One login session of the process's uid, as logind reports it."""

    session_id: str
    uid: int
    session_class: str
    session_type: str
    remote: bool
    state: str

    def graphical(self, uid: int) -> bool:
        """Whether this is a live local graphical login of the person ``uid``."""
        return (
            self.uid == uid
            and self.session_class == "user"
            and self.session_type in ("x11", "wayland")
            and not self.remote
            and self.state in ("active", "online")
        )


@dataclass(frozen=True)
class BindingFacts:
    """Everything the rule reads, gathered while the process is held."""

    expected_uid: int
    owner_uid: int
    scope: ScopeKind
    scope_session: str | None
    system_unit: str | None
    user_unit: str | None
    sessions: tuple[SessionFacts, ...] | None
    boot_before: str
    boot_after: str


@dataclass(frozen=True)
class Binding:
    """The session a process is bound to."""

    session_id: str
    via: BindingVia


class SessionBindingRefusedError(Exception):
    """The rule refused to bind the process; ``reason`` says why."""

    def __init__(self, reason: BindingRefusal) -> None:
        """Keep the typed reason."""
        super().__init__(reason.value)
        self.reason = reason


def bind_session(facts: BindingFacts) -> Binding:
    """Bind the process the facts describe, or raise the reason it cannot be bound."""
    if not facts.boot_before or not facts.boot_after:
        raise SessionBindingRefusedError(BindingRefusal.LOOKUP_FAILED)
    if facts.boot_before != facts.boot_after:
        raise SessionBindingRefusedError(BindingRefusal.BOOT_CHANGED)
    if facts.owner_uid != facts.expected_uid:
        raise SessionBindingRefusedError(BindingRefusal.OWNER_MISMATCH)
    if facts.scope is ScopeKind.SESSION:
        if facts.scope_session is None or facts.scope_session == "":
            raise SessionBindingRefusedError(BindingRefusal.LOOKUP_FAILED)
        return Binding(facts.scope_session, BindingVia.SCOPE)
    if facts.scope is ScopeKind.FAILED:
        raise SessionBindingRefusedError(BindingRefusal.LOOKUP_FAILED)
    manager = f"user@{facts.owner_uid}.service"
    if facts.system_unit != manager or facts.user_unit is None or facts.user_unit == "":
        raise SessionBindingRefusedError(BindingRefusal.OUTSIDE_USER_MANAGER)
    if facts.sessions is None:
        raise SessionBindingRefusedError(BindingRefusal.LOOKUP_FAILED)
    graphical = [session for session in facts.sessions if session.graphical(facts.owner_uid)]
    if not graphical:
        raise SessionBindingRefusedError(BindingRefusal.NO_GRAPHICAL_SESSION)
    if len(graphical) > 1:
        raise SessionBindingRefusedError(BindingRefusal.SEVERAL_GRAPHICAL_SESSIONS)
    if graphical[0].state != "active":
        raise SessionBindingRefusedError(BindingRefusal.GRAPHICAL_SESSION_INACTIVE)
    return Binding(graphical[0].session_id, BindingVia.USER_MANAGER)
