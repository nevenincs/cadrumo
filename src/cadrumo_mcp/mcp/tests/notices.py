"""The notices a connection serves when its profile stores no output language: in the settings default."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from cadrumo.core.i18n.render import output_language

from ..protocol_contract import MCP_TOOL_CATALOGUE, sign_in_remedy_notice
from ..served_words import McpNotice, notice


def default_notice(which: McpNotice, **values: object) -> str:
    """Word ``which`` as a connection without a profile language serves it."""
    return notice(which, output_language(), **values)


def default_sign_in_remedy(code: str, facts: Mapping[str, Any] | None = None) -> str | None:
    """The remedy a connection that nothing admits words for the runtime's refusal ``code``, if any."""
    which = sign_in_remedy_notice(code, facts)
    return None if which is None else default_notice(which)


def profile_view_storing_no_language(page_kinds: tuple[object, ...]) -> SimpleNamespace:
    """A profile's preferences page, as the registered view reads it, where no output language is stored."""
    return SimpleNamespace(items=lambda _kind: (), record_revision=1, content_digest="0" * 64)


def integer_refusal(tool: str, field: str, fault: str = "out_of_range") -> dict[str, object]:
    """The refusal of a call whose ``field`` is no whole number within the limits ``tool`` declares for it."""
    declared = next(schema for name, _key, schema in MCP_TOOL_CATALOGUE if name == tool)["properties"][field]
    limits = {"minimum": declared["minimum"], "maximum": declared["maximum"]}
    message = default_notice(McpNotice.FIELD_OUT_OF_RANGE, field=field, **limits)
    return {
        "outcome": "refused",
        "code": "invalid_request",
        "faults": [{"location": [field], "type": fault, "message": message, **limits}],
    }


def text_refusal(field: str) -> dict[str, object]:
    """The refusal of a call whose ``field`` takes text and was given something else."""
    message = default_notice(McpNotice.FIELD_NOT_TEXT, field=field)
    return {
        "outcome": "refused",
        "code": "invalid_request",
        "faults": [{"location": [field], "type": "wrong_type", "message": message}],
    }
