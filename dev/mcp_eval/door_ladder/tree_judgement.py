"""The pure judgement of the bundled-agent rung: the tree session in the person's inventory and what the agent relayed.

These read only documents the runtime and the agent produced, so they are
judged here apart from the processes that produce them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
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


def relayed_admission(results: list[str]) -> str:
    """Describe the status result the agent relayed; secondary evidence, never the judgment."""
    for text in results:
        try:
            relayed = json.loads(text)
            content = json.loads(relayed["content"]) if isinstance(relayed, dict) else None
        except (ValueError, KeyError, TypeError):
            continue
        structured = content.get("structuredContent") if isinstance(content, dict) else None
        if isinstance(structured, dict):
            return "admitted" if held_status(structured) is not None else "not admitted"
    return "unreadable"
