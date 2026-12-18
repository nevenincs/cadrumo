"""The own-account add material admits an account without an IBAN on the prompt and the machine channel."""

from __future__ import annotations

import pytest

from cadrumo.tests.english_locale_fixture import english_locale_fixture

from .. import ledger_account_commands
from ..ledger_account_commands import OwnAccountAddSecrets

__all__ = ["english_locale_fixture"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_SEPA_IBAN = "ES9121000418450200051332"


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """Answer the no-echo console prompts in order, recording each prompt asked."""
    asked: list[str] = []
    queue = list(answers)

    def answer(prompt: str) -> str:
        asked.append(prompt)
        return queue.pop(0)

    monkeypatch.setattr(ledger_account_commands, "prompt_secret_no_echo", answer)
    return asked


def test_a_blank_iban_at_the_prompt_adds_an_account_that_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answers(monkeypatch, "   ")
    secrets = ledger_account_commands._prompted_add_secrets()
    assert secrets.iban is None
    assert secrets.swift_bic == ""
    assert asked == ["IBAN (leave blank if the account has none): "]


def test_a_sepa_iban_at_the_prompt_asks_for_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answers(monkeypatch, _SEPA_IBAN)
    secrets = ledger_account_commands._prompted_add_secrets()
    assert secrets.iban is not None
    assert secrets.iban.get_secret_value() == _SEPA_IBAN
    assert len(asked) == 1


def test_the_machine_channel_admits_material_without_an_iban() -> None:
    assert OwnAccountAddSecrets.model_validate({}).iban is None
