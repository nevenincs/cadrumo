"""Bounded locale registrations for the words the MCP service serves its client."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .fstring_registry import FStringKeyRegistration


def mcp_dynamic_registrations() -> tuple[FStringKeyRegistration, ...]:
    """Enumerate each tool's title, description and worded arguments, and every notice, from their declarations.

    ``cadrumo_mcp.mcp.served_words`` builds these keys from a tool's name, an
    argument's path and a :class:`McpNotice` value, so the declared tools and
    the notice enumeration are the complete value sets.
    """
    from cadrumo_mcp.mcp.protocol_contract import MCP_ARGUMENT_DESCRIPTIONS, MCP_TOOL_NAMES
    from cadrumo_mcp.mcp.served_words import (
        NOTICE_KEY_PREFIX,
        McpNotice,
        argument_description_key,
        tool_word_key,
    )

    from .fstring_registry import FStringKeyRegistration

    tools = tuple(sorted(MCP_TOOL_NAMES))
    return (
        FStringKeyRegistration(
            description="mcp.tool.<tool>.title (MCP_TOOL_NAMES)",
            key_factory=lambda tool: tool_word_key(tool, "title"),
            values=tools,
        ),
        FStringKeyRegistration(
            description="mcp.tool.<tool>.description (MCP_TOOL_NAMES)",
            key_factory=lambda tool: tool_word_key(tool, "description"),
            values=tools,
        ),
        FStringKeyRegistration(
            description="mcp.tool.<tool>.argument.<path>.description (MCP_ARGUMENT_DESCRIPTIONS)",
            key_factory=lambda key: key,
            values=tuple(
                sorted(
                    argument_description_key(tool, path)
                    for tool, paths in MCP_ARGUMENT_DESCRIPTIONS.items()
                    for path in paths
                )
            ),
        ),
        FStringKeyRegistration(
            description="mcp.notice.* (McpNotice)",
            key_factory=lambda value: f"{NOTICE_KEY_PREFIX}{value}",
            values=tuple(notice.value for notice in McpNotice),
        ),
    )


__all__ = ["mcp_dynamic_registrations"]
