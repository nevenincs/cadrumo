"""The notices a connection serves when its profile stores no output language: in the settings default."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from cadrumo.core.i18n.render import output_language

from ..protocol_contract import sign_in_remedy_notice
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
