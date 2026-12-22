"""A first-quarter Modelo 130 whose expenses cannot be read from the records, over real encrypted storage.

The filer keeps a sale of base 2.000,00 + 21 % IVA, invoiced and collected in
February, and declares the accrual criterion (RIRPF art. 7) for the year. A
50,00 payment in February settles a purchase, and the supplier corrects it by
10,00 dollars with no exchange rate, so how much the purchase falls by is not
known in euros and the expenses before the simplified provision cannot be worked out for the quarter: box 02 is left without a figure
rather than read as zero, and every box worked out from it with it. Box 01 is
the sale's base, 2.000,00. Last year's net activity income is stated as
13.000,00, above the 12.000 euro limit of RIRPF art. 110.3.c, so box 13 is 0,00.
All identifiers and amounts are synthetic.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from ....adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.invoices.transaction_linking import link_invoice_transaction_catalogues
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.invoice_legal_classification import invoice_class_rectificativa
from ....domain.categories.spending_category import SpendingCategory
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.user_profile.values import UserProfileFact
from ..modelo_operator_work_storage import SeededOperatorWork

SALE_BASE = Decimal("2000.00")
PRIOR_NET_INCOME = Decimal("13000")
PRIOR_NET_INCOME_BINDING = "irpf.previous_year_economic_activity_net_income"
EXPENSES_BINDING = "modelo-130-actividad-economica-gastos-cumulative"
UNPLACED_EXPENSES_CASILLA = "gastos-deducibles-previos"
#: The number of the purchase, and of the correction of it in dollars with no exchange rate.
PURCHASE_INVOICE = "R-0212"
UNPRICED_INVOICE = "RC-0213"


def accrual_criterion(year: int) -> UserProfileFact:
    """The filer's declared accrual criterion for the year."""
    return UserProfileFact.model_validate(
        {
            "path": "irpf.activity_income_imputation_criterion",
            "value": "devengo",
            "valid_from": date(year, 1, 1),
            "valid_to": date(year, 12, 31),
        }
    )


def _movement(name: str, on: date, amount: Decimal, *, incoming: bool) -> Transaction:
    kept = datetime(on.year, on.month, on.day, 9, tzinfo=UTC)
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=name,
                booked_date=on,
                value_date=on,
                amount=amount,
                currency="EUR",
                counterparty="Contraparte",
                description=name,
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="e" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=kept,
                    provider_name="manual",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING if incoming else TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": None if incoming else SpendingCategory.from_registry("software_suscripcion"),
            "classified_at": kept,
            "classified_by": "manual",
        }
    )


def _received_invoice(
    bucket_id: str, number: str, base: Decimal, *, on: date, operation: PinnedAuthorityOperation
) -> Invoice:
    return build_catalogue_invoice(
        bucket_id=bucket_id,
        kind=InvoiceKind.RECEIVED,
        counterparty_name="Proveedor SL",
        counterparty_tax_id="B00010017",
        counterparty_country="ES",
        invoice_number=number,
        issued_at=on,
        taxable_base=base,
        iva_rate=Decimal("0"),
        currency="EUR",
        retention_amount=None,
        iva_category=None,
        rate_provider=build_catalogue_creation_ports(bucket_id=bucket_id, operation=operation).rate_provider,
        operation=operation,
    )


def _unpriced_correction(bucket_id: str, *, on: date, operation: PinnedAuthorityOperation) -> Invoice:
    """The supplier's correction of the purchase by 10,00 USD, which carries no exchange rate."""
    priced = _received_invoice(bucket_id, UNPRICED_INVOICE, Decimal("10.00"), on=on, operation=operation)
    # The identity is worked out again, since the currency is part of it.
    stated = priced.model_dump(mode="python", exclude={"invoice_id"})
    return Invoice.model_validate(
        {
            **stated,
            "currency": "USD",
            "invoice_class": invoice_class_rectificativa(authority=operation),
            "series": "RC",
            "rectifies_invoice_number": PURCHASE_INVOICE,
        }
    )


def keep_unplaced_expense_quarter(work: SeededOperatorWork, *, operation: PinnedAuthorityOperation) -> None:
    """Store the quarter's records and state last year's net income through the production edit executor."""
    year = work.work_unit.filing_year
    bucket_id = work.work_unit.bucket_id
    with bundled_indexed_authority().operation() as operation:
        sale = build_catalogue_invoice(
            bucket_id=bucket_id,
            kind=InvoiceKind.ISSUED,
            counterparty_name="Alfa SL",
            counterparty_tax_id="B00010009",
            counterparty_country="ES",
            invoice_number="V-0210",
            issued_at=date(year, 2, 10),
            taxable_base=SALE_BASE,
            iva_rate=Decimal("21"),
            currency="EUR",
            retention_amount=None,
            iva_category=None,
            rate_provider=build_catalogue_creation_ports(bucket_id=bucket_id, operation=operation).rate_provider,
            operation=operation,
        )
    income = _movement("cobro-v-0210", date(year, 2, 10), Decimal("2420.00"), incoming=True)
    with bundled_indexed_authority().operation() as operation:
        purchase = _received_invoice(
            bucket_id, PURCHASE_INVOICE, Decimal("50.00"), on=date(year, 2, 12), operation=operation
        )
        correction = _unpriced_correction(bucket_id, on=date(year, 2, 13), operation=operation)
    expense = _movement("pago-r-0212", date(year, 2, 12), Decimal("50.00"), incoming=False)
    linked = link_invoice_transaction_catalogues(
        InvoiceCatalogue.model_validate({"invoices": {each.invoice_id: each for each in (sale, purchase, correction)}}),
        TransactionCatalogue.from_transactions((income, expense), authority=operation),
        invoice_id=sale.invoice_id,
        transaction_id=income.transaction_id,
    )
    linked = link_invoice_transaction_catalogues(
        linked.invoices,
        linked.transactions,
        invoice_id=purchase.invoice_id,
        transaction_id=expense.transaction_id,
    )
    work.ports.invoice_repository.save(linked.invoices, operation=operation)
    work.ports.transaction_repository.save(linked.transactions, operation=operation)
    stated = work.apply(
        binding=(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=PRIOR_NET_INCOME_BINDING),
                kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
                value=PRIOR_NET_INCOME,
            ),
        )
    )
    if stated.refusal is not None:
        raise AssertionError(f"last year's net income was refused: {stated.refusal!r}")
