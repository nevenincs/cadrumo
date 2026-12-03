"""A declaration with no work unit is refused by name, with its creation as the remedy.

``modelo work calculate --modelo 303 --year <year> --period 2T`` on a profile
that never created that declaration used to stop at the runtime's access check
with the bare token ``operation_denied``. Every verb that addresses a work unit
by modelo, year and period (calculate, verify, file, status, export) now
reaches the read that refuses it, which names the declaration and offers
``modelo work create`` for exactly that modelo, year and period. Driven through
the real CLI and the profile's worker on an empty profile.
"""

from __future__ import annotations

import json

import pytest

from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from .ledger_ux_support import invoke, ledger_ux_bucket_session

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]
__all__ = ["ledger_ux_bucket_session"]

_YEAR = filing_year_envelope().horizon
_DECLARATION = ("--modelo", "303", "--year", str(_YEAR), "--period", "2T")


@pytest.mark.parametrize(
    "verb",
    [
        ("work", "calculate"),
        ("work", "verify"),
        ("work", "file"),
        ("work", "status"),
        ("export", "--output", "modelo-303.txt"),
    ],
    ids=["calculate", "verify", "file", "status", "export"],
)
def test_a_declaration_with_no_work_unit_is_named_and_offers_its_creation(verb: tuple[str, ...]) -> None:
    """The refusal names the 303 2T declaration of its year in words and its remedy creates it."""
    result = invoke(["--language", "en", "--format", "json", "app", "modelo", *verb, *_DECLARATION])

    assert result.exit_code != 0, result.output
    error = json.loads(result.output)["error"]
    assert error["code"] == "ERROR_MODELO_WORK_ADDRESS_NOT_FOUND", result.output
    assert error["message"] == tr(
        "errors.error.modelo_work_declaration_absent", locale="en", modelo="303", period="2T", year=str(_YEAR)
    )
    assert "operation_denied" not in result.output
    action = error["action"]
    assert action["action"]["cli_path"] == ["aeat", "app", "modelo", "work", "create"]
    bindings = {binding["argument_name"]: binding for binding in action["argument_bindings"]}
    assert {name: binding["value"] for name, binding in bindings.items()} == {
        "modelo": "303",
        "year": _YEAR,
        "period": "2T",
    }
    assert all(binding["status"] == "resolved" for binding in bindings.values())


def test_a_named_work_unit_that_does_not_exist_is_not_offered_a_creation() -> None:
    """An identity names no declaration to create, so the access check still refuses it plainly."""
    result = invoke(["--language", "en", "--format", "json", "app", "modelo", "work", "status", "0123456789ab"])

    assert result.exit_code != 0, result.output
    assert "modelo work create" not in result.output
    assert '"create"' not in result.output
