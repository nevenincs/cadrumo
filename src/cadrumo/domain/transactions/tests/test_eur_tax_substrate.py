"""The euro base and cuota a stored rate gives, and every reason it gives none.

Hand figures: 100.01 GBP at 1.1665 is 116.661665 EUR, half up to the cent
116.66 (LIVA art. 79.Once converts the base; ``money-2`` rounds it); the cuota
is the tipo on that euro base, 116.66 × 0.21 = 24.4986, half up 24.50. A
recargo at the published 5.2 % rides on the same euro base (LIVA art. 161):
116.66 × 0.052 = 6.06632, half up 6.07.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...currency.service import ECB_RATE_SOURCE_ID, OPERATOR_DECLARED_RATE_SOURCE
from ..errors import TransactionValidationError
from ..eur_tax_substrate import (
    EurTaxSubstrate,
    EurTaxSubstrateDerivationRefusal,
    EurTaxSubstrateOrigin,
    derive_eur_tax_substrate,
    stated_eur_tax_substrate,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_DEVENGO = date(filing_year_envelope().horizon, 6, 15)


def _derive(
    *,
    currency: str = "GBP",
    taxable_base: Decimal | None = Decimal("100.01"),
    iva_rate: Decimal | None = Decimal("0.21"),
    recargo_amount: Decimal | None = None,
    recargo_rate: Decimal | None = None,
    fx_rate: Decimal | None = Decimal("1.1665"),
    rate_date: str | None = _DEVENGO.isoformat(),
    rate_source: str | None = ECB_RATE_SOURCE_ID,
    devengo_date: date = _DEVENGO,
) -> EurTaxSubstrate:
    return derive_eur_tax_substrate(
        currency=currency,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        recargo_amount=recargo_amount,
        recargo_rate=recargo_rate,
        fx_rate=fx_rate,
        rate_date=rate_date,
        rate_source=rate_source,
        devengo_date=devengo_date,
    )


def _refusal(changes: dict[str, Any]) -> str:
    with pytest.raises(TransactionValidationError) as refused:
        _derive(**changes)
    assert refused.value.context is not None
    return str(refused.value.context["reason"])


def test_the_base_is_converted_and_the_cuota_follows_from_it_rounded_half_up() -> None:
    derived = _derive()

    assert (derived.taxable_base_eur, derived.iva_amount_eur) == (Decimal("116.66"), Decimal("24.50"))
    assert derived.origin is EurTaxSubstrateOrigin.DERIVED_FROM_STORED_RATE
    assert (derived.rate, derived.rate_date, derived.rate_source) == (Decimal("1.1665"), _DEVENGO, ECB_RATE_SOURCE_ID)


def test_a_rate_the_person_declared_is_admitted() -> None:
    assert _derive(rate_source=OPERATOR_DECLARED_RATE_SOURCE).rate_source == OPERATOR_DECLARED_RATE_SOURCE


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"currency": "EUR"}, EurTaxSubstrateDerivationRefusal.NOT_FOREIGN_CURRENCY),
        ({"fx_rate": None}, EurTaxSubstrateDerivationRefusal.RATE_MISSING),
        ({"rate_date": None}, EurTaxSubstrateDerivationRefusal.RATE_MISSING),
        ({"rate_source": "synthetic-reference"}, EurTaxSubstrateDerivationRefusal.RATE_SOURCE_NOT_OFFICIAL),
        ({"rate_source": None}, EurTaxSubstrateDerivationRefusal.RATE_SOURCE_NOT_OFFICIAL),
        ({"devengo_date": _DEVENGO - timedelta(days=1)}, EurTaxSubstrateDerivationRefusal.RATE_NOT_AT_DEVENGO),
        ({"taxable_base": None}, EurTaxSubstrateDerivationRefusal.NATIVE_FIGURES_MISSING),
        ({"iva_rate": None}, EurTaxSubstrateDerivationRefusal.NATIVE_FIGURES_MISSING),
        ({"recargo_amount": Decimal("5.20")}, EurTaxSubstrateDerivationRefusal.RECARGO_RATE_NOT_PUBLISHED),
    ],
)
def test_a_stored_fact_that_cannot_give_the_figures_is_refused_with_its_reason(
    changes: dict[str, Any], reason: EurTaxSubstrateDerivationRefusal
) -> None:
    assert _refusal(changes) == reason.value


def test_a_zero_recargo_is_no_recargo() -> None:
    derived = _derive(recargo_amount=Decimal(0))

    assert derived.taxable_base_eur == Decimal("116.66")
    assert derived.recargo_amount_eur is None


def test_a_recargo_is_the_published_rate_on_the_euro_base_rounded_half_up() -> None:
    derived = _derive(recargo_amount=Decimal("5.20"), recargo_rate=Decimal("0.052"))

    assert (derived.taxable_base_eur, derived.iva_amount_eur, derived.recargo_amount_eur) == (
        Decimal("116.66"),
        Decimal("24.50"),
        Decimal("6.07"),
    )


def test_a_row_without_a_recargo_derives_none_whatever_rate_is_offered() -> None:
    assert _derive(recargo_rate=Decimal("0.052")).recargo_amount_eur is None


def test_a_stated_recargo_is_held_with_the_pair() -> None:
    stated = stated_eur_tax_substrate(
        taxable_base_eur=Decimal("116.70"), iva_amount_eur=Decimal("24.51"), recargo_amount_eur=Decimal("6.07")
    )

    assert stated.recargo_amount_eur == Decimal("6.07")


def test_a_stated_pair_carries_no_conversion() -> None:
    stated = stated_eur_tax_substrate(taxable_base_eur=Decimal("116.70"), iva_amount_eur=Decimal("24.51"))

    assert stated.origin is EurTaxSubstrateOrigin.STATED
    assert (stated.rate, stated.rate_date, stated.rate_source) == (None, None, None)


@pytest.mark.parametrize(
    "fields",
    [
        {"taxable_base_eur": Decimal("1.001"), "iva_amount_eur": Decimal("0.21"), "origin": "stated"},
        {"taxable_base_eur": Decimal("-1.00"), "iva_amount_eur": Decimal("0.21"), "origin": "stated"},
        {
            "taxable_base_eur": Decimal("1.00"),
            "iva_amount_eur": Decimal("0.21"),
            "recargo_amount_eur": Decimal("0.052"),
            "origin": "stated",
        },
        {
            "taxable_base_eur": Decimal("1.00"),
            "iva_amount_eur": Decimal("0.21"),
            "recargo_amount_eur": Decimal("-0.05"),
            "origin": "stated",
        },
        {"taxable_base_eur": Decimal("1.00"), "iva_amount_eur": Decimal("0.21"), "origin": "derived_from_stored_rate"},
        {
            "taxable_base_eur": Decimal("1.00"),
            "iva_amount_eur": Decimal("0.21"),
            "origin": "stated",
            "rate": Decimal("1.1"),
        },
    ],
)
def test_a_pair_that_is_not_euro_cents_or_misnames_its_conversion_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        EurTaxSubstrate.model_validate(fields)
