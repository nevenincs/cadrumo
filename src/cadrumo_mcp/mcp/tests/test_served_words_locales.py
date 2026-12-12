"""Every word the MCP service serves is authored in every supported language, and none is served in another.

The service words its tool list, remedies, notices and entry-point help from
the ``mcp.`` catalogue keys. A key missing from one locale would be served as
a humanised key name, and a locale that copies the English source would serve
English to a person who chose another language, so both are refused here.
"""

from __future__ import annotations

import pytest

from cadrumo.core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from cadrumo.core.i18n.render import locale_map, lookup_translation

from ..protocol_contract import MCP_ARGUMENT_DESCRIPTIONS, MCP_TOOL_NAMES, mcp_tool_catalogue
from ..served_words import McpNotice, argument_description_key, notice, tool_word_key

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]

_SOURCE = "en"


def _served_keys() -> frozenset[str]:
    """Every ``mcp.`` key the English source authors, and every key the service builds from its declarations."""
    authored = {key for key in locale_map(_SOURCE) if key.startswith("mcp.")}
    built = {
        *(tool_word_key(name, part) for name in MCP_TOOL_NAMES for part in ("title", "description")),
        *(argument_description_key(name, path) for name, paths in MCP_ARGUMENT_DESCRIPTIONS.items() for path in paths),
        *(f"mcp.notice.{which.value}" for which in McpNotice),
    }
    return frozenset(authored | built)


@pytest.mark.parametrize("locale", SUPPORTED_OUTPUT_LANGUAGES)
def test_every_served_key_is_authored_and_not_blank(locale: str) -> None:
    missing = sorted(key for key in _served_keys() if not (lookup_translation(key, locale=locale) or "").strip())

    assert missing == [], locale


@pytest.mark.parametrize("locale", [language for language in SUPPORTED_OUTPUT_LANGUAGES if language != _SOURCE])
def test_a_translated_locale_serves_no_english_sentence(locale: str) -> None:
    english = {key: lookup_translation(key, locale=_SOURCE) for key in _served_keys()}
    copied = sorted(
        key for key, text in english.items() if text is not None and lookup_translation(key, locale=locale) == text
    )
    served = dict((name, description) for name, description, _schema in mcp_tool_catalogue(locale))
    source = dict((name, description) for name, description, _schema in mcp_tool_catalogue(_SOURCE))

    assert copied == [], locale
    assert [name for name in served if served[name] == source[name]] == [], locale
    assert notice(McpNotice.SIGN_IN_REMEDY, locale) != notice(McpNotice.SIGN_IN_REMEDY, _SOURCE)
