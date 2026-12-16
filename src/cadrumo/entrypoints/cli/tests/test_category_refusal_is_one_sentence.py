"""An unknown `--category-id` is refused with one sentence, by the operation that holds the catalogue.

The spending categories are a governed registry catalogue, so only an operation holding the pinned
authority can say whether a value is one of them. The command surfaces used to pre-check it, once in
the shared ledger support module and once inside the rule command, with different wording behind
different locale keys; the rule command's copy pasted all 42 category ids inline. Both copies are
gone: ``ledger allocate`` and ``ledger rule add`` submit the operator's text and render the
operation's refusal, which names the rejected value and one accepted id. The refusal itself is
asserted through the allocate executor and the real CLI; these hold what a reader cannot see from
the call site: that no surface validates the category again, and that the surviving wording keeps
its placeholders in every locale.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_LOCALES = ("en", "es", "ca", "hu")
_LOCALES_ROOT = Path(__file__).resolve().parents[3] / "locales"
_CATALOGUE_GUIDANCE = {
    "en": "catalogue",
    "es": "catálogo",
    "ca": "catàleg",
    "hu": "katalógus",
}


def test_no_command_module_validates_the_category_itself() -> None:
    """The surface submits the operator's text; a second validator here is what drifted before."""
    cli_root = Path(__file__).resolve().parents[1]
    definers = sorted(
        path.name
        for path in cli_root.glob("*.py")
        if any(
            isinstance(node, ast.FunctionDef) and node.name.lstrip("_") == "validate_category_id"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    )
    assert definers == []


def test_the_displaced_wording_is_gone_from_every_catalogue() -> None:
    """A key nothing reaches is a translation burden and a false choice.

    Left in place it invites the next author to reach for it, reintroducing
    the divergence this removed.
    """
    present = [
        locale
        for locale in _LOCALES
        if "invalid_category"
        in yaml.safe_load((_LOCALES_ROOT / locale / "cli.yml").read_text(encoding="utf-8"))["cli"]["ledger"]["errors"]
    ]

    assert not present, f"displaced category wording still catalogued in: {present}"


@pytest.mark.parametrize("locale", _LOCALES)
def test_the_surviving_wording_is_present_in_this_locale(locale: str) -> None:
    """``tr`` humanises a missing key rather than raising, so absence is silent.

    The placeholders are checked too: without them the operator is told a
    category was rejected but not which, nor what a valid one looks like.
    """
    catalogue = yaml.safe_load((_LOCALES_ROOT / locale / "cli.yml").read_text(encoding="utf-8"))
    wording = str(catalogue["cli"]["ledger"]["errors"].get("unknown_category", ""))

    assert wording.strip(), f"{locale} has no wording for an unknown category"
    # Both placeholders carry the ``!r`` conversion so the id is quoted in the
    # sentence: a bare value hides the leading or trailing space that produced
    # the typo in the first place.
    assert "{category!r}" in wording
    assert "{example!r}" in wording
    assert _CATALOGUE_GUIDANCE[locale] in wording.casefold(), f"{locale} lost catalogue guidance"
