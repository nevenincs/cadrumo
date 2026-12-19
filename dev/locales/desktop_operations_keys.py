"""Declared desktop shell keys for the Operations page.

A run is named by the words the operation history serves for it, in the window's language; the page
holds no operation words of its own. These keys are only its chrome: the title, the notice that the
page lists and never runs anything, its states, the words for a run whose operation the product no
longer words, the words for a page the window no longer has, and one word per closed value of the
lifecycle, the effect and the receipt outcome. Those members are read from the enums the history
read serves, so the window cannot word a list of its own that drifts from what is served, and a
value the product adds is declared with it until its word is authored.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition


def _members(enum: type[StrEnum]) -> tuple[str, ...]:
    """The served value of each member, in declaration order."""
    return tuple(member.value for member in enum)


DESKTOP_OPERATIONS_FAMILIES: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "desktop.operations.lifecycle.": _members(OperationLifecycle),
        "desktop.operations.effect.": _members(OperationEffect),
        "desktop.operations.outcome.": _members(OperationTerminalCondition),
    }
)

_CHROME_KEYS: Final[frozenset[str]] = frozenset(
    {
        "desktop.operations.cancellation_requested",
        "desktop.operations.copy_failed",
        "desktop.operations.copy_reference",
        "desktop.operations.filter.clear",
        "desktop.operations.filter.empty",
        "desktop.operations.filter.from",
        "desktop.operations.filter.label",
        "desktop.operations.filter.outcome_any",
        "desktop.operations.filter.page_any",
        "desktop.operations.filter.to",
        "desktop.operations.reference_copied",
        "desktop.operations.count",
        "desktop.operations.empty",
        "desktop.operations.error_code",
        "desktop.operations.failed",
        "desktop.operations.field_effect",
        "desktop.operations.field_outcome",
        "desktop.operations.loading",
        "desktop.operations.loading_more",
        "desktop.operations.more_failed",
        "desktop.operations.orientation",
        "desktop.operations.panes.label",
        "desktop.operations.panes.status",
        "desktop.operations.panes.status_resize",
        "desktop.operations.read_again",
        "desktop.operations.refresh",
        "desktop.operations.refusal_ref",
        "desktop.operations.result_not_stored",
        "desktop.operations.result_stored",
        "desktop.operations.settled",
        "desktop.operations.shown_on",
        "desktop.operations.show_more",
        "desktop.operations.signed_out",
        "desktop.operations.started",
        "desktop.operations.title",
        "desktop.operations.unnamed",
        "desktop.operations.page_retired",
        "desktop.operations.unreadable",
        "desktop.operations.unverifiable",
        "desktop.operations.updated",
    }
)

DESKTOP_OPERATIONS_KEYS: Final[frozenset[str]] = _CHROME_KEYS | frozenset(
    f"{prefix}{member}" for prefix, members in DESKTOP_OPERATIONS_FAMILIES.items() for member in members
)
