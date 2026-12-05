"""Every Modelo 349 operation key the invoice form offers reads as words in every language."""

from __future__ import annotations

import pytest

from cadrumo.core.aggregation import IntracomOperationType
from cadrumo.core.i18n.render import lookup_translation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_KEY_FAMILY = "desktop.ledger.invoices.operation_word."


@pytest.mark.parametrize("locale", ["es", "en", "ca", "hu"])
def test_each_operation_key_has_words_not_the_bare_letter(locale: str) -> None:
    for member in IntracomOperationType:
        words = lookup_translation(f"{_KEY_FAMILY}{member.value}", locale=locale)
        assert words is not None and words, f"operation key {member.value!r} has no {locale} words"
        assert words != member.value
        assert len(words) > 8
        assert not words.startswith(("Clave", "Key", "Clau", f"{member.value} "))


def test_the_spanish_words_follow_the_registro_design_key_list() -> None:
    """Orden HAC/174/2020, registro de operador, position 133 (clave de operación)."""
    expected = {
        "E": "Entregas intracomunitarias exentas",
        "A": "Adquisiciones intracomunitarias sujetas",
        "I": "Adquisiciones intracomunitarias de servicios",
        "S": "Prestaciones intracomunitarias de servicios realizadas",
    }
    for key, words in expected.items():
        assert lookup_translation(f"{_KEY_FAMILY}{key}", locale="es") == words
