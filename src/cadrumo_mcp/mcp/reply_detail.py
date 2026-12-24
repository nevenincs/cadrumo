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


def reply_in_detail(tool: str, value: dict[str, Any], arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Return a tool's reply in the detail its call asked for."""
    if tool != "status" or value.get("outcome") != "status" or arguments.get(DETAIL_ARGUMENT) == ReplyDetail.FULL:
        return value
    return _compact_status(value)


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
