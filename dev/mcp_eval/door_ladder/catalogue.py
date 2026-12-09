"""The closed catalogue: 23 rungs towards an outside agent reading and writing with a key, and 3 kept green.

Each rung names the parts its pass condition needs and the sub-checks that
join it later, each with parts of its own. A rung that needs an input the run
may lack (a mode, a package, a second host) names that input. The catalogue is
closed: a rung is added only by changing the governing plan, then here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from .parts import (
    ACTIVITY,
    CLOCK_ACT,
    CONNECTION_TICKET,
    DECISION_RECORDS,
    DOOR_HTTP,
    DOOR_PIPE,
    DOOR_REGISTRATION,
    KEY_LIST_EXPIRY,
    KEY_PATH,
    KEY_REMOVE,
    REACHABILITY,
    REDACTION_KEY,
    REFUSAL_COUNTS,
    SESSION_END_ACT,
    SURFACE_PIN,
    SWITCH,
    Part,
)


class RunInput(StrEnum):
    """An input a run is given or lacks; a rung or sub-check without its input is ``not_run``."""

    ATTACH_MODE = "attach mode with a running starter"
    PACKAGE = "a verified native package"
    SECOND_HOST = "a second host"
    SCREEN_LOCK = "a host the run may lock"
    AGENT_PROBE = "the external-agent probe"


@dataclass(frozen=True, slots=True)
class SubCheck:
    """A part of a rung's pass condition that joins later, with its own parts and input."""

    name: str
    parts: tuple[Part, ...] = ()
    needs: RunInput | None = None


@dataclass(frozen=True, slots=True)
class Rung:
    """One rung: its id, slug, the parts it needs, its later-joining sub-checks and its input."""

    id: str
    slug: str
    parts: tuple[Part, ...]
    sub_checks: tuple[SubCheck, ...] = ()
    needs: RunInput | None = None
    keep_green: bool = False


_RECORDS: Final = SubCheck("decision-record", (DECISION_RECORDS,))
"""Exactly one typed decision record per admission or refusal the rung caused."""

_DOOR_STARTED: Final = (DOOR_HTTP, DOOR_PIPE)
"""A door its starter can start; R20 needs only this and the switch, and admission with a key joins it later."""


def _rung(identifier: str, slug: str, parts: tuple[Part, ...], *later: SubCheck, needs: RunInput | None = None) -> Rung:
    return Rung(identifier, slug, parts, (*later, _RECORDS), needs)


RUNGS: Final = (
    _rung("R01", "door.lifecycle", _DOOR_STARTED),
    _rung("R02", "door.registered", (*_DOOR_STARTED, DOOR_REGISTRATION, CONNECTION_TICKET)),
    _rung("R03", "door.listener", (*_DOOR_STARTED, SWITCH)),
    _rung("R04", "http.no-bearer", KEY_PATH),
    _rung(
        "R05",
        "key.refused-set",
        KEY_PATH,
        SubCheck("timing-bound", (REFUSAL_COUNTS,)),
        SubCheck("removed-key", (KEY_REMOVE,)),
        SubCheck("expired-key", (CLOCK_ACT,)),
    ),
    _rung("R06", "key.admitted", KEY_PATH),
    _rung("R07", "mcp.handshake.legacy", KEY_PATH),
    _rung("R08", "mcp.handshake.modern", KEY_PATH),
    _rung("R09", "mcp.tools", KEY_PATH, SubCheck("surface-pin", (SURFACE_PIN,))),
    _rung("R10", "read.profile", KEY_PATH),
    _rung("R11", "read.sign-in-independent", KEY_PATH, SubCheck("screen-lock", needs=RunInput.SCREEN_LOCK)),
    _rung("R12", "write.readback", KEY_PATH),
    _rung(
        "R13",
        "person-acts.refused",
        KEY_PATH,
        SubCheck("clock-act", (CLOCK_ACT,)),
        SubCheck("session-act", (SESSION_END_ACT,)),
        SubCheck("surface-absence", (SURFACE_PIN,)),
    ),
    _rung("R14", "retire.switch-off", KEY_PATH),
    _rung("R15", "retire.key-removed", (*KEY_PATH, KEY_REMOVE)),
    _rung("R16", "retire.key-expired", (*KEY_PATH, CLOCK_ACT), SubCheck("listed-expired", (KEY_LIST_EXPIRY,))),
    _rung("R17", "retire.starter-exit", (*_DOOR_STARTED, DOOR_REGISTRATION)),
    _rung("R18", "activity.recorded", (*KEY_PATH, ACTIVITY)),
    _rung("R19", "hygiene.no-key", KEY_PATH, SubCheck("planted-line", (REDACTION_KEY,))),
    _rung(
        "R20",
        "reach.non-loopback",
        (*_DOOR_STARTED, SWITCH),
        SubCheck("key-admitted", KEY_PATH),
        SubCheck("remote-host", KEY_PATH, needs=RunInput.SECOND_HOST),
        SubCheck("conditions", (REACHABILITY,)),
    ),
    _rung("R21", "starter.desktop", KEY_PATH, needs=RunInput.ATTACH_MODE),
    _rung("R22", "starter.packaged", KEY_PATH, needs=RunInput.ATTACH_MODE),
    _rung("R23", "agent.external", KEY_PATH, needs=RunInput.AGENT_PROBE),
    Rung(
        "K1",
        "inside.bundled-agent",
        (),
        (
            SubCheck("session-origin"),
            SubCheck("switch-states", (SWITCH,)),
            SubCheck("origin-record", (DECISION_RECORDS,)),
            SubCheck("screen-lock", needs=RunInput.SCREEN_LOCK),
        ),
        RunInput.PACKAGE,
        keep_green=True,
    ),
    Rung("K2", "inside.console", (), (_RECORDS,), RunInput.PACKAGE, keep_green=True),
    Rung("K3", "legacy.stdio-key", (), (_RECORDS,), RunInput.PACKAGE, keep_green=True),
)
"""The closed catalogue, in report order."""


def rung(slug: str) -> Rung:
    """Return the catalogue rung with ``slug``."""
    return next(item for item in RUNGS if item.slug == slug)
