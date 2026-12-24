"""How much of a reply the client is served: the facts an agent acts on, or the whole of it.

A client reads every reply again on each later request of its conversation, so
a reply leaves out by default what repeats another tool's answer. This is an
MCP presentation of a reply already made: it decides no outcome, and a denial,
a refusal and an effect that is not known are served in either detail.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final, cast

from cadrumo.core.operations import OperationEffect, OperationLifecycle

DETAIL_ARGUMENT: Final = "detail"
"""The argument by which a call names the detail it is answered in."""


class ReplyDetail(StrEnum):
    """What a tool that takes ``detail`` can be asked for."""

    COMPACT = "compact"
    """What an agent acts on; served when the call names no detail."""
    FULL = "full"
    """Everything the reply was made of."""


_STATUS_ENVELOPE: Final = frozenset({"session", "grant_required", "build", "status"})
"""The members of a status reply only the full one carries: how the session was admitted, the build and the runtime's
own status document, which lists every operation the session admits."""

_STATUS_DENIAL: Final = ("denial", "human_resume_refusal", "recovery_remaining_seconds")
"""The runtime status fields that say why a held session is denied, each null when it is not."""

_SETTLED_FACTS: Final = ("effect", "failure_error_code", "diagnostic_ref")
"""The observed facts of a settled operation its completion does not repeat; the last two are null unless it failed."""

_DOCUMENT_ENVELOPE: Final = frozenset({"definition_contract_digest", "result_projection_version", "result_schema"})
"""The members of a result document that name its schema rather than say what happened."""


def reply_in_detail(tool: str, value: dict[str, Any], arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return a tool's reply in the detail its call asked for."""
    if arguments.get(DETAIL_ARGUMENT) == ReplyDetail.FULL:
        return value
    if tool == "status" and value.get("outcome") == "status":
        return _compact_status(value)
    if tool == "execute" and value.get("outcome") == "submitted":
        return _compact_execution(value)
    return value


def _compact_status(value: dict[str, Any]) -> dict[str, Any]:
    """Say whether the session is held, for which profile, on which surface and until when, and any denial."""
    compact = {key: item for key, item in value.items() if key not in _STATUS_ENVELOPE}
    held = value.get("status")
    if not isinstance(held, dict):
        # No session, or a door's, whose reply names its profile itself.
        return compact
    status = cast(dict[str, Any], held)
    compact |= {"profile_id": status["profile_id"], "session_expires_at": status["session_expires_at"]}
    return compact | {key: status[key] for key in _STATUS_DENIAL if status[key] is not None}


def _member(value: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    member = value.get(name)
    return cast(dict[str, Any], member) if isinstance(member, dict) else None


def _compact_execution(value: dict[str, Any]) -> dict[str, Any]:
    """Leave out of a completed execution what its completion already answers.

    Only a completion that was read stands for the observation, and only of an
    operation observed settled with a known effect. Work still under way,
    waiting for a person or of unknown effect, and a read that was lost, keep
    the whole reply. A start keeps its place unless it is a plain
    acknowledgement: one refused, lost or made before says something of its own.
    """
    completion = _member(value, "completion")
    if completion is None or completion.get("outcome") != "reply":
        return value
    compact = dict(value)
    if (reply := _member(value, "reply")) is not None:
        observation = _member(reply, "observation") or {}
        projection = _member(observation, "projection") or {}
        if (
            projection.get("lifecycle") != OperationLifecycle.TERMINAL.value
            or projection.get("effect", OperationEffect.UNKNOWN.value) == OperationEffect.UNKNOWN.value
        ):
            return value
        del compact["reply"]
        compact |= {name: projection[name] for name in _SETTLED_FACTS if projection.get(name) is not None}
    if (_member(value, "start") or {}).get("kind") == "operation_acknowledged":
        del compact["start"]
    compact["receipt"] = {"operation_id": value["receipt"]["operation_id"]}
    if (document := _member(completion, "document")) is not None:
        released = {name: item for name, item in document.items() if name not in _DOCUMENT_ENVELOPE}
        compact["completion"] = {**completion, "document": released}
    return compact
