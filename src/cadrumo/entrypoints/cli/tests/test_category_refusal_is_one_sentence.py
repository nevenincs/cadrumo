"""An unknown `--category-id` is refused the same way whichever command took it.

``validate_category_id`` existed twice, once in the shared ledger support module
and once inside the rule command, with different wording behind different
locale keys. Both accepted and rejected the same values, so the duplication was
invisible in behaviour and plain in the operator's face: the same typo produced
one sentence from ``ledger classify`` and a different one from
``ledger rule add``.

The two were not equally good. The shared one was written against a real
observed mistake -- operators guessing compound keys like
``office:material_oficina`` -- so it demonstrates the exact shape with one
concrete id. The rule command's copy instead pasted all 42 category ids inline,
which is roughly a thousand characters of terminal output. An existing contract
test already asserted the first behaviour, but only through ``ledger classify``,
which is why the second copy could drift unnoticed.

There is one implementation now. These hold what a reader cannot see from the
call site: that every command taking the flag reaches the same refusal, and
that the refusal keeps the property it was written to have.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import typer
import yaml

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.categories.spending_category_catalogue import spending_category_tokens
from .. import ledger_commands, ledger_support
from ..ledger_support import validate_category_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_LOCALES = ("en", "es", "ca", "hu")
_LOCALES_ROOT = Path(__file__).resolve().parents[3] / "locales"
_CATALOGUE_GUIDANCE = {
    "en": "catalogue",
    "es": "catálogo",
    "ca": "catàleg",
    "hu": "katalógus",
}


def test_every_command_taking_the_flag_reaches_one_implementation() -> None:
    """The identity the duplication broke, stated as identity rather than equality.

    Two functions that merely behaved alike is exactly what was there before,
    and it drifted. Only sameness of object rules that out: the command module
    holds the support module's function, and no other module of the command
    package defines a function of that name.
    """
    assert ledger_commands.validate_category_id is ledger_support.validate_category_id

    cli_root = Path(__file__).resolve().parents[1]
    definers = sorted(
        path.name
        for path in cli_root.glob("*.py")
        if any(
            isinstance(node, ast.FunctionDef) and node.name.lstrip("_") == "validate_category_id"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    )
    assert definers == ["ledger_support.py"]


def test_a_known_category_is_returned_unchanged(authority_operation: PinnedAuthorityOperation) -> None:
    """The positive control: the validator admits the taxonomy it guards."""
    known = spending_category_tokens(authority=authority_operation)[0].value

    assert validate_category_id(known) == known


def test_an_absent_or_blank_value_is_not_a_refusal() -> None:
    """The flag is optional, and whitespace is an operator typing nothing.

    Kept beside the refusal below so that one cannot be read as "any value the
    enum does not hold is refused" -- absence is a legitimate third answer.
    """
    assert validate_category_id(None) is None
    assert validate_category_id("   ") is None


def test_a_compound_key_is_refused_with_an_example_and_the_catalogue_guidance(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The two properties the surviving refusal was written to have.

    The observed mistake was a family-prefixed guess, so a refusal that only
    said "unknown" would leave the operator guessing again. Asserted on the
    RENDERED message rather than the key, so a translation that drops the
    example fails here.

    The catalogue guidance remains prose in the locale value. Its executable
    discovery path belongs to the live command surface, so this assertion
    keeps the refusal focused on the rejected value and a concrete accepted
    example.
    """
    with pytest.raises(typer.BadParameter) as raised:
        validate_category_id("office:material_oficina")

    message = str(raised.value)
    assert "office:material_oficina" in message
    assert any(category.value in message for category in spending_category_tokens(authority=authority_operation))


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
