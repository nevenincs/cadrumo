"""A per-row calculation diagnostic names its movement by date and amount and its invoice by number."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import IvaRate, PaymentStatus, invoice_class_ordinaria
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...actividad_asset.tests.ledger_support import acquisition_transaction
from ...aggregation.source_mesh import CalculationSourceDiagnostic, CalculationSourceRow
from ...aggregation.tests.ledger_source_mesh_support import InMemoryTransactionCatalogueRepository
from ...aggregation.tests.received_invoice_withholding_support import InvoiceReader
from ..diagnostic_row_subjects import with_row_subjects

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def _invoice_catalogue(number: str) -> tuple[Invoice, InvoiceCatalogue]:
    movement = acquisition_transaction()
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        invoice = Invoice.model_validate(
            {
                "kind": InvoiceKind.RECEIVED,
                "invoice_number": number,
                "invoice_class": invoice_class_ordinaria(authority=operation),
                "issued_at": movement.raw.booked_date.isoformat(),
                "counterparty_name": "Proveedor SL",
                "counterparty_tax_id": "B00015016",
                "counterparty_country": "ES",
                "base_total": Decimal("100.00"),
                "iva_total": Decimal("21.00"),
                "grand_total": Decimal("121.00"),
                "currency": "EUR",
                "payment_status": PaymentStatus.PENDING,
                "lines": (
                    InvoiceLine(
                        description=number,
                        quantity=Decimal("1"),
                        unit_price=Decimal("100.00"),
                        subtotal=Decimal("100.00"),
                        iva_rate=IvaRate.from_registry("RATE_21"),
                        iva_amount=Decimal("21.00"),
                    ),
                ),
            }
        )
        return invoice, InvoiceCatalogue(invoices={invoice.invoice_id: invoice})


def _ledger(*rows: Transaction, authority: GovernedFactSource) -> InMemoryTransactionCatalogueRepository:
    ledger = InMemoryTransactionCatalogueRepository(bucket_id="diagnostic-row-subjects")
    ledger.save(
        TransactionCatalogue.from_transactions(rows, authority=authority), operation=pinned_operation_for_tests()
    )
    return ledger


def _diagnostic(source_ref: str | None) -> CalculationSourceDiagnostic:
    return CalculationSourceDiagnostic(
        reason="source_domain_not_ready", source_kind="ledger_iva_aggregation", message="held", source_ref=source_ref
    )


def test_a_movement_is_named_by_its_date_and_amount_and_an_invoice_by_its_number() -> None:
    first = acquisition_transaction(provider_id="a", amount=Decimal("80.00"), taxable_base=None, iva_amount=None)
    second = acquisition_transaction(
        provider_id="b",
        amount=Decimal("45.10"),
        taxable_base=None,
        iva_amount=None,
        booked_date=first.raw.booked_date + timedelta(days=3),
    )
    invoice, catalogue = _invoice_catalogue("F-0042")
    ledger = _ledger(first, second, authority=pinned_operation_for_tests())

    named = with_row_subjects(
        (
            _diagnostic(f"transaction:{first.transaction_id}"),
            _diagnostic(f"ledger_transaction:{second.transaction_id}"),
            _diagnostic(f"invoice:{invoice.invoice_id}"),
            _diagnostic("prorrata:not-a-row"),
            _diagnostic(None),
        ),
        transactions=ledger,
        invoices=InvoiceReader(catalogue),
        operation=pinned_operation_for_tests(),
    )

    assert [diagnostic.row for diagnostic in named] == [
        CalculationSourceRow(on=first.raw.booked_date, amount="80.00"),
        CalculationSourceRow(on=second.raw.booked_date, amount="45.10"),
        CalculationSourceRow(number="F-0042"),
        None,
        None,
    ]


def test_a_row_the_catalogue_no_longer_holds_stays_unnamed() -> None:
    ledger = _ledger(authority=pinned_operation_for_tests())

    named = with_row_subjects(
        (_diagnostic("transaction:" + "f" * 64), _diagnostic("invoice:" + "e" * 64)),
        transactions=ledger,
        invoices=InvoiceReader(InvoiceCatalogue(invoices={})),
        operation=pinned_operation_for_tests(),
    )

    assert [diagnostic.row for diagnostic in named] == [None, None]


def test_a_row_cannot_be_named_by_nothing() -> None:
    with pytest.raises(ValueError, match="named by its number"):
        CalculationSourceRow()


@pytest.mark.parametrize("amount", ["1e2", "+5.00", "05.00", "ten"])
def test_a_row_amount_is_canonical_decimal_text(amount: str) -> None:
    with pytest.raises(ValueError, match="decimal text"):
        CalculationSourceRow(amount=amount)
