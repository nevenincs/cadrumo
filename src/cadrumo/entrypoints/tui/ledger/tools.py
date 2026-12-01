"""Screens a Ledger area offers beyond its own body, attached as named tools.

An area body shows the area's main work; a tool is a further screen reached
from it, such as account setup from the overview or a rule editor from
classification. Tools are given to the workspace from outside, so a domain can
add one without editing the area screens or the workspace's injection.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ....application.ledger.workspace import LedgerWorkspaceArea

if TYPE_CHECKING:
    from .controller import LedgerWorkspaceController
    from .workspace_screen import LedgerWorkspaceScreen

_KEY_PATTERN: Final = re.compile(r"ledger\.tool\.[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")


@dataclass(frozen=True, slots=True)
class LedgerToolV1:
    """One further screen an area offers, named in the operator's language."""

    key: str
    """Stable identity, ``ledger.tool.<domain>.<name>``; unique within one workspace."""
    label_key: str
    """Locale key of the name the area lists the tool under."""
    area: LedgerWorkspaceArea
    """The area that lists the tool and that Back returns to."""
    build: Callable[[LedgerWorkspaceController], LedgerWorkspaceScreen]
    """Build the tool's screen over the workspace as it stands when chosen."""
    action_ids: tuple[str, ...] = ()
    """The operator actions whose served way out the tool performs, so the Ledger opens on it for them."""
    in_palette: bool = False
    """Whether the command palette lists the tool by its own name, opening the Ledger straight onto it."""

    def __post_init__(self) -> None:
        """Refuse a key outside the tool namespace or an empty label key."""
        if _KEY_PATTERN.fullmatch(self.key) is None:
            raise ValueError("a Ledger tool key must read ledger.tool.<domain>.<name>")
        if not self.label_key:
            raise ValueError("a Ledger tool needs a label key")


def require_unique_tool_keys(tools: tuple[LedgerToolV1, ...]) -> None:
    """Refuse two tools that share a key or an action, which would make a selection or a way out ambiguous."""
    keys = [tool.key for tool in tools]
    if len(set(keys)) != len(keys):
        raise ValueError("Ledger tool keys must be unique within one workspace")
    actions = [action_id for tool in tools for action_id in tool.action_ids]
    if len(set(actions)) != len(actions):
        raise ValueError("a Ledger action must be performed by one tool within one workspace")


def tool_for_action(tools: tuple[LedgerToolV1, ...], action_id: str | None) -> LedgerToolV1 | None:
    """Return the tool that performs ``action_id``, or that the palette lists under that key; else ``None``."""
    if action_id is None:
        return None
    return next(
        (tool for tool in tools if action_id in tool.action_ids or (tool.in_palette and tool.key == action_id)),
        None,
    )


def tool_palette_entries(tools: tuple[LedgerToolV1, ...]) -> tuple[tuple[str, str], ...]:
    """Each way into a tool from outside the Ledger, with the locale key of the tool's name.

    Every operator action a tool performs comes first, named by the tool that
    performs it, then each tool the palette lists under its own key.
    """
    return (
        *((action_id, tool.label_key) for tool in tools for action_id in tool.action_ids),
        *((tool.key, tool.label_key) for tool in tools if tool.in_palette),
    )


__all__ = ["LedgerToolV1", "require_unique_tool_keys", "tool_for_action", "tool_palette_entries"]
