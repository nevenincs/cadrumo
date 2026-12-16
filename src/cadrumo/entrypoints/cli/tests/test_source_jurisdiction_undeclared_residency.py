"""The CLI words the application's source-jurisdiction refusals; it decides none.

Which taxpayer conditions oblige an operator to state a source jurisdiction,
and when an unresolved jurisdiction stays ``None`` rather than ``ES``, is
decided by the application operation under its pinned authority (see
``application/ledger/tests/test_source_jurisdiction_policy.py``). What the CLI
owns is the sentence for each refusal code the add operation returns.
"""

from __future__ import annotations

from pathlib import Path
from typing import get_args

import pytest
import yaml

from ....application.ledger.ledger_add_contracts import LedgerAddSourceJurisdictionCode
from ..operation_ledger_add import SOURCE_JURISDICTION_REFUSAL_LOCALE_KEYS

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_LOCALES = ("en", "es", "ca", "hu")
_LOCALES_ROOT = Path(__file__).resolve().parents[3] / "locales"


def test_every_refusal_code_the_application_can_return_has_a_sentence_here() -> None:
    """An unworded code would fall through to the generic validation message."""
    unworded = [
        code
        for code in get_args(LedgerAddSourceJurisdictionCode)
        if code not in SOURCE_JURISDICTION_REFUSAL_LOCALE_KEYS
    ]

    assert not unworded, f"no refusal wording for: {unworded}"


def test_no_wording_is_kept_for_a_code_the_application_never_returns() -> None:
    """The other direction: a sentence nobody can reach is a sentence that misleads."""
    assert frozenset(SOURCE_JURISDICTION_REFUSAL_LOCALE_KEYS) == frozenset(get_args(LedgerAddSourceJurisdictionCode))


@pytest.mark.parametrize("locale", _LOCALES)
def test_each_refusal_is_worded_in_this_locale(locale: str) -> None:
    """``tr`` humanises a missing key rather than raising, so absence is silent."""
    catalogue = yaml.safe_load((_LOCALES_ROOT / locale / "cli.yml").read_text(encoding="utf-8"))
    add = catalogue["cli"]["ledger"]["add"]

    missing = [
        key
        for key in SOURCE_JURISDICTION_REFUSAL_LOCALE_KEYS.values()
        if not str(add.get(key.rsplit(".", 1)[-1], "")).strip()
    ]

    assert not missing, f"{locale} has no wording for: {missing}"
