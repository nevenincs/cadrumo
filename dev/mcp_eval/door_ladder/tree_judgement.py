"""The pure judgement of the bundled-agent rung: the tree session in the person's inventory and what the agent relayed.

These read only documents the runtime and the agent produced, so they are
judged here apart from the processes that produce them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from .evaluation import LadderCheckError
from .verdicts import RungState

ORIGIN_PART: Final = "runtime.session-origin"
"""The inventory field naming who started a service-tree session; named missing while it is absent."""
HOSTED_AGENT_ORIGIN: Final = "hosted_agent"


def held_status(content: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the held session a status reply shows, or ``None`` when it shows no admission."""
    if content.get("authenticated") is True and isinstance(content.get("profile_id"), str):
        return content
    held = content.get("status")
    return held if isinstance(held, dict) and isinstance(held.get("session_id"), str) else None


def _operations(session: Mapping[str, Any]) -> frozenset[str]:
    scope = session.get("scope")
    operations = scope.get("operations") if isinstance(scope, dict) else None
    names: set[str] = set()
    for item in operations if isinstance(operations, list) else ():
        if isinstance(item, str):
            names.add(item)
    return frozenset(names)


def tree_session(before: list[dict[str, Any]], during: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the one session that appeared under the agent service's session, checked against it.

    It must be new, not a person's own, a child of a session that was there
    before the run and is not a person's own (the service's), of the same
    profile, and its scope must lie within the service's.
    """
    known = {item.get("session_id") for item in before}
    by_id = {item.get("session_id"): item for item in during}
    appeared = [item for item in during if item.get("session_id") not in known and item.get("kind") != "human"]
    if len(appeared) != 1:
        raise LadderCheckError(f"{len(appeared)} sessions appeared under the service tree for its tool server")
    session = appeared[0]
    parent = by_id.get(session.get("parent_session_id"))
    if parent is None or parent.get("session_id") not in known or parent.get("kind") == "human":
        raise LadderCheckError("the tool server's session does not descend from the agent service's session")
    if session.get("profile_id") != parent.get("profile_id"):
        raise LadderCheckError("the tool server's session is of another profile than the service's")
    operations = _operations(session)
    if not operations or not operations <= _operations(parent):
        raise LadderCheckError("the tool server's session scope is not within the service's")
    return session


def origin_sub_check(session: Mapping[str, Any]) -> tuple[RungState, str]:
    """Judge the session's origin once the inventory names it; until then it is the missing part."""
    origin = session.get("origin")
    if origin is None:
        return RungState.NOT_REACHABLE, ORIGIN_PART
    if origin != HOSTED_AGENT_ORIGIN:
        return RungState.FAIL, "the tool server's session names another origin than the hosted agent"
    return RungState.PASSED, "the tool server's session names the hosted agent as its origin"


@dataclass(frozen=True, slots=True)
class RelayedStatus:
    """The status result the agent relayed: ``admitted``, ``not admitted`` or ``unreadable``, and its session."""

    reading: str
    session_id: str | None = None


def relayed_status(results: list[str]) -> RelayedStatus:
    """Read the status result the agent relayed from the tool server: whether it held a session, and which."""
    for text in results:
        try:
            relayed = json.loads(text)
            content = json.loads(relayed["content"]) if isinstance(relayed, dict) else None
        except (ValueError, KeyError, TypeError):
            continue
        structured = content.get("structuredContent") if isinstance(content, dict) else None
        if not isinstance(structured, dict):
            continue
        held = structured.get("status")
        session_id = held.get("session_id") if isinstance(held, dict) else None
        if structured.get("authenticated") is True and isinstance(session_id, str):
            return RelayedStatus("admitted", session_id)
        return RelayedStatus("not admitted")
    return RelayedStatus("unreadable")


def judge_relayed(relayed: RelayedStatus, session: Mapping[str, Any]) -> str:
    """Require a readable relay to name the session that appeared; an unreadable one stays secondary evidence.

    The tool server's own status reply, carried back through the agent, is the
    one fact that ties the session in the person's inventory to the mounted
    tool server rather than to any other child the service may open.
    """
    if relayed.reading == "not admitted":
        raise LadderCheckError("the tool server's own status reply held no session")
    if relayed.reading == "admitted" and relayed.session_id != session.get("session_id"):
        raise LadderCheckError("the tool server's own status reply holds another session than the one that appeared")
    return "the tool server's status names that session" if relayed.reading == "admitted" else "relay unreadable"
