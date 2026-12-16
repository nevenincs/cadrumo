"""A REAGP compensation booked on a purchase is the cuota of casilla 42.

A buyer from a farmer, forester or fisher under the régimen especial de la
agricultura, ganadería y pesca pays the seller a compensación a tanto alzado
(LIVA arts. 130.Tres and 131): the sale price times the percentage of art.
130.Cinco in force when the right to it arises, 12 % for agricultural or
forestry products and 10,5 % for livestock or fishing products since 1
September 2012. The buyer deducts it like a cuota soportada (art. 134.Uno) in
Modelo 303 box 42. The ledger refused such a row whatever it stated, so box 42
could never be fed.

Oracle, at every supported year: a 200,00 purchase with its compensation at
12 % puts 24,00 in box 42 and at 10,5 % puts 21,00. A rate of 11 % is no
percentage the law dates, so the row is refused and box 42 stays empty.

Real-behaviour: the real ledger classifier, the typed source mesh resolver and
the published 303 bindings of each year. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.bienes_inversion.register import BienesInversionIvaRegister
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.iva.deduction_facts import IvaDeductionClassificationProvenance
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..iva_ledger import IvaLedgerAggregationIssueReason, aggregate_iva_ledger_observations
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)
from .ledger_transaction_support import iva_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("200.00")
_CASILLA_42 = "modelo-303-casilla-42-compensaciones-reagp-cuota"


def _purchase(year: int, rate: str, compensation: str) -> Transaction:
    """A purchase from a REAGP seller: the bank paid the price plus the compensation."""
    amount = Decimal(compensation)
    row = iva_transaction(
        "reagp-purchase",
        direction=TransactionDirection.OUTGOING,
        amount=_BASE + amount,
        taxable_base=_BASE,
        iva_amount=amount,
        booked_date=date(year, 2, 10),
        iva_category=IvaCategory("reagp_compensation"),
        counterparty_country="ES",
    )
    return row.model_copy(
        update={
            "iva_rate": Decimal(rate),
            "deduction_fact_kind": IvaDeductionFactKind.from_registry("reagp_compensation"),
            "deduction_provenance": IvaDeductionClassificationProvenance(
                authority=IvaDeductionEvidenceAuthority.from_registry("reagp_receipt"),
                source_locator="receipt:reagp-purchase",
                evidence_digest="b" * 64,
            ),
        }
    )


def _resolve(year: int, row: Transaction, *, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation)
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=repository,
            invoice_repository=empty_invoice_repository(),
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=Period.from_year_and_code(year, "1T"),
                revision=published_snapshot("303", filing_year=year, period="1T").revision,
                operation=operation,
            ),
        )


def _issues(year: int, row: Transaction, operation: PinnedAuthorityOperation) -> set[IvaLedgerAggregationIssueReason]:
    aggregation = aggregate_iva_ledger_observations(
        TransactionCatalogue.from_transactions((row,), authority=operation),
        period=Period.from_year_and_code(year, "1T"),
        ledger_profile_id=BUCKET_ID,
        investment_asset_register=BienesInversionIvaRegister(),
        investment_asset_profile_id=BUCKET_ID,
        operation=operation,
    )
    return {issue.reason for issue in aggregation.issues if issue.transaction_id == row.transaction_id}


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize(
    ("rate", "compensation"),
    [("0.12", "24.00"), ("0.105", "21.00")],
    ids=["agricola-forestal", "ganadero-pesquero"],
)
def test_a_dated_percentage_puts_the_compensation_in_casilla_42(
    year: int, rate: str, compensation: str, *, operation: PinnedAuthorityOperation
) -> None:
    row = _purchase(year, rate, compensation)

    resolution = _resolve(year, row, operation=operation)

    assert resolution.binding_values.get(_CASILLA_42) == Decimal(compensation), resolution.binding_values
    assert row.transaction_id in resolution.source_transaction_ids
    assert _issues(year, row, operation) == set()


@pytest.mark.parametrize("year", _YEARS)
def test_a_rate_the_law_does_not_date_is_refused(year: int, *, operation: PinnedAuthorityOperation) -> None:
    row = _purchase(year, "0.11", "22.00")

    resolution = _resolve(year, row, operation=operation)

    assert resolution.binding_values.get(_CASILLA_42, Decimal("0")) == Decimal("0"), resolution.binding_values
    assert IvaLedgerAggregationIssueReason.UNSUPPORTED_IVA_RATE in _issues(year, row, operation)


@pytest.mark.parametrize("year", _YEARS)
def test_a_compensation_that_disagrees_with_its_percentage_is_refused(
    year: int, *, operation: PinnedAuthorityOperation
) -> None:
    row = _purchase(year, "0.12", "21.00")

    resolution = _resolve(year, row, operation=operation)

    assert resolution.binding_values.get(_CASILLA_42, Decimal("0")) == Decimal("0"), resolution.binding_values
    assert _issues(year, row, operation)
