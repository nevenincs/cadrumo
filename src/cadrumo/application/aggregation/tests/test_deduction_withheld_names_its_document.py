"""A deduction left out for want of its document names that document, not an invoice.

LIVA art. 97.Uno names the document that alone justifies each deduction: the
invoice (1.º, 2.º, 4.º), the liquidation document of an import (3.º) and the
REAGP receipt (5.º); art. 97.Dos names the rectifying document. Fact 0085 maps
each deduction kind to that authority. A received row with none of it on file
was always reported as missing its invoice, so the ledger and the calculation
note asked for a factura the import, REAGP or rectification row cannot have.

Oracle, at every supported year: an import or a rectification with no document
on file is reported under the reason that names its document, and the
calculation marks it apart from the invoice-less rows. A domestic purchase still
names its invoice. A REAGP row has no row shape the ledger admits as a
deduction today (its compensation is not an IVA tipo), so it is refused earlier
and verification names its receipt from that refusal.

Real-behaviour: the real ledger classifier, the registry's fact 0085, the typed
source mesh resolver and the published 303 bindings of each year. No mocks,
stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.iva_deduction_fact import IvaDeductionFactKind
from ....core.period import Period
from ....domain.bienes_inversion.register import BienesInversionIvaRegister
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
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

# (category, deduction kind, rate, cuota, gross, country, expected reason, expected marker)
_ROWS = {
    "import": (
        "import_third_country",
        "import_current",
        "0.21",
        "42.00",
        "200.00",
        "US",
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_IMPORT_DOCUMENT,
        "iva_deduction_withheld_without_document",
    ),
    "rectification": (
        "domestic_general",
        "rectification",
        "0.21",
        "42.00",
        "242.00",
        "ES",
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_RECTIFICATION_DOCUMENT,
        "iva_deduction_withheld_without_document",
    ),
    "domestic": (
        "domestic_general",
        "domestic_current",
        "0.21",
        "42.00",
        "242.00",
        "ES",
        IvaLedgerAggregationIssueReason.MISSING_DEDUCTION_INVOICE,
        "iva_deduction_withheld_without_invoice",
    ),
}


def _row(year: int, category: str, kind: str, rate: str, cuota: str, gross: str, country: str) -> Transaction:
    """A received row stating its deduction kind and holding no document that justifies it."""
    quota = Decimal(cuota)
    row = iva_transaction(
        "undocumented-deduction",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal(gross),
        # Import IVA is paid at customs, so the bank movement is the base alone.
        taxable_base=Decimal(gross) if category == "import_third_country" else Decimal(gross) - quota,
        iva_amount=quota,
        booked_date=date(year, 2, 10),
        iva_category=IvaCategory(category),
        counterparty_country=country,
    )
    return row.model_copy(
        update={
            "iva_rate": Decimal(rate),
            "deduction_fact_kind": IvaDeductionFactKind.from_registry(kind),
            "deduction_provenance": None,
        }
    )


def _repository(row: Transaction, *, operation: PinnedAuthorityOperation) -> InMemoryTransactionCatalogueRepository:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation)
    return repository


def _resolve(year: int, row: Transaction) -> CalculationSourceResolution:
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=_repository(row, operation=operation),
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


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("kind", sorted(_ROWS))
def test_a_row_without_its_document_is_reported_under_that_document(
    year: int, kind: str, *, operation: PinnedAuthorityOperation
) -> None:
    category, deduction_kind, rate, cuota, gross, country, reason, marker = _ROWS[kind]
    row = _row(year, category, deduction_kind, rate, cuota, gross, country)

    aggregation = aggregate_iva_ledger_observations(
        TransactionCatalogue.from_transactions((row,), authority=operation),
        period=Period.from_year_and_code(year, "1T"),
        ledger_profile_id=BUCKET_ID,
        investment_asset_register=BienesInversionIvaRegister(),
        investment_asset_profile_id=BUCKET_ID,
        operation=operation,
    )
    resolution = _resolve(year, row)

    reasons = {issue.reason for issue in aggregation.issues if issue.transaction_id == row.transaction_id}
    markers = {
        diagnostic.reason
        for diagnostic in resolution.diagnostics
        if diagnostic.source_ref == f"transaction:{row.transaction_id}"
    }
    withheld = {"iva_deduction_withheld_without_invoice", "iva_deduction_withheld_without_document"}
    assert reason in reasons, aggregation.issues
    assert markers & withheld == {marker}, resolution.diagnostics
