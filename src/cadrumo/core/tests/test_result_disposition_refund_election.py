"""Which modelos leave a negative result to the filer's carry-or-refund election.

The Modelo 303 diseño declares both "C (solicitud de compensación)" and
"D (devolución)", so its filer chooses; the Modelo 100 XSD declares D, R and X
for a negative result but no compensación, so there is nothing to choose.
"""

from __future__ import annotations

import pytest

from ..result_disposition import result_disposition_offers_refund_election

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def test_modelo_303_offers_the_refund_election() -> None:
    assert result_disposition_offers_refund_election("303") is True


def test_modelo_100_offers_no_refund_election() -> None:
    assert result_disposition_offers_refund_election("100") is False


def test_a_modelo_without_a_codified_spec_offers_none() -> None:
    assert result_disposition_offers_refund_election("999") is False
