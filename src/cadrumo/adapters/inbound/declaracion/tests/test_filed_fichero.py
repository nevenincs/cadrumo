"""A filed fichero reads into the casillas, header facts and coordinate it states."""

from __future__ import annotations

from decimal import Decimal

import pytest

from .....core.casilla_value_kind import CasillaValueKind
from ..filed_fichero import observed_value_kind

pytestmark = [pytest.mark.unit, pytest.mark.hex_inbound_adapter]


def test_kind_and_token_rules_agree_on_what_a_boolean_is() -> None:
    """The kind and the stored spelling answer one question and must not diverge.

    A value spelled with the artefact's own boolean token while labelled numeric
    is exactly the disagreement the kind exists to prevent.
    """
    assert observed_value_kind(True) is CasillaValueKind.BOOLEAN
    assert observed_value_kind(False) is CasillaValueKind.BOOLEAN
    assert observed_value_kind(Decimal("1")) is CasillaValueKind.NUMERIC
    assert observed_value_kind(1) is CasillaValueKind.NUMERIC
    assert observed_value_kind("CL SANITIZADA") is CasillaValueKind.TEXT
