"""Every path that reads a foreign row's euro tax figures takes the held pair or the one rounded conversion.

A synthetic GBP expense of 121.01 (base 100.01, IVA 21.00) stores the rate
1.1665. Converted at that rate and rounded to the cent half up (the registry's
``money-2`` rule): base 100.01 × 1.1665 = 116.661665 → 116.66, IVA 21.00 ×
1.1665 = 24.4965 → 24.50, gross 121.01 × 1.1665 = 141.158165 → 141.16. The
Renta readers and the IVA derivation take the same figure from the same
function; once the row holds its own euro pair (LIVA art. 79.Once), every
reader takes that pair instead.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.currency.service import ECB_RATE_SOURCE_ID, eur_at_rate
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.eur_tax_substrate import derive_eur_tax_substrate, stated_eur_tax_substrate
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..currency_predicates import effective_eur_iva_amount, effective_eur_taxable_base

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_ON = date(filing_year_envelope().horizon, 3, 14)
_RATE = Decimal("1.1665")


def _gbp_expense() -> Transaction:
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id="gbp-expense",
                booked_date=_ON,
                value_date=_ON,
                amount=Decimal("121.01"),
                currency="GBP",
                counterparty="Example Supplies Ltd",
                description="Office supplies",
                provenance=RawProvenance(
                    source_path=Path("synthetic.csv"),
                    source_sha256="a" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=datetime(_ON.year, 3, 15, tzinfo=UTC),
                    provider_name="manual",
                ),
                raw_fields={},
            ),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            "taxable_base": Decimal("100.01"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("21.00"),
            "fx_rate": _RATE,
            "value_in_eur": Decimal("141.16"),
            "rate_source": ECB_RATE_SOURCE_ID,
            "rate_date": _ON.isoformat(),
        }
    )


def test_a_row_without_its_own_pair_converts_at_its_rate_rounded_to_the_cent() -> None:
    row = _gbp_expense()

    assert effective_eur_taxable_base(row) == Decimal("116.66")
    assert effective_eur_iva_amount(row) == Decimal("24.50")
    assert eur_at_rate(row.raw.amount, _RATE) == row.value_in_eur


def test_the_derived_base_is_the_figure_the_renta_reader_takes() -> None:
    row = _gbp_expense()
    derived = derive_eur_tax_substrate(
        currency="GBP",
        taxable_base=row.taxable_base,
        iva_rate=row.iva_rate,
        recargo_amount=None,
        recargo_rate=None,
        fx_rate=row.fx_rate,
        rate_date=row.rate_date,
        rate_source=row.rate_source,
        devengo_date=_ON,
    )

    assert derived.taxable_base_eur == effective_eur_taxable_base(row)


def test_a_held_pair_is_what_every_reader_takes() -> None:
    stated = stated_eur_tax_substrate(taxable_base_eur=Decimal("116.70"), iva_amount_eur=Decimal("24.51"))
    row = _gbp_expense().model_copy(update={"eur_tax_substrate": stated, "eur_tax_substrate_history": (stated,)})

    assert effective_eur_taxable_base(row) == Decimal("116.70")
    assert effective_eur_iva_amount(row) == Decimal("24.51")
