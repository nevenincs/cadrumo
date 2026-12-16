"""Recargo-equivalencia source-mesh screening contracts for Modelo 303."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from functools import cache
from typing import override

import pytest
from test_support.authority_operation import pinned_operation_for_tests

import cadrumo.application.aggregation.modelo_bindings_iva as modelo_bindings
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from .....application.aggregation.source_mesh import CalculationSourceContext
from .....application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from .....core.period import Period
from .....domain.bienes_inversion.register import BienesInversionIvaRegister
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.schema import ModeloRevision
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from .....domain.invoices.models import Invoice, InvoiceLine
from .....domain.iva.schema import InvoiceKind as CatalogueInvoiceKind
from .....domain.transactions.date_partition import LedgerDatePartition
from .....domain.transactions.models import TransactionCatalogue
from .....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...storage.sql.secure_objects import SecureObjectRepository
from ..catalogue_reads import InvoiceCatalogueReadAdapter
from ..invoices import InvoiceCatalogueRepository
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .published_authority_support import published_authority_operation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "28282828-2828-4828-8828-282828282828"


class _EmptyInvoiceCatalogueReader:
    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return InvoiceCatalogue()


class _EmptyTransactionCatalogueReader(InMemoryLedgerReads):
    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return TransactionCatalogue()

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.load(operation=operation).values()
                if transaction.transaction_id in named
            ),
            authority=operation,
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        return LedgerDatePartition(in_window=TransactionCatalogue(), index_complete=True)


class LedgerIvaAggregationSourceResolver(modelo_bindings.LedgerIvaAggregationSourceResolver):
    """Bind injected real repositories to an explicit empty Bienes authority."""

    def __init__(
        self,
        *,
        transaction_repository: TransactionCatalogueRepository,
        invoice_repository: InvoiceCatalogueRepository | None = None,
        objects: SecureObjectRepository,
    ) -> None:
        super().__init__(
            transaction_repository=transaction_repository,
            invoice_catalogue_read_ports=InvoiceCatalogueReadPorts(
                invoice_reader=(
                    _EmptyInvoiceCatalogueReader()
                    if invoice_repository is None
                    else InvoiceCatalogueReadAdapter(repository=invoice_repository)
                ),
                transaction_reader=_EmptyTransactionCatalogueReader(),
            ),
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=transaction_repository.bucket_id,
                objects=objects,
            ),
            investment_asset_register=BienesInversionIvaRegister(),
            investment_asset_profile_id=transaction_repository.bucket_id,
        )


@cache
def _m303_revision() -> ModeloRevision:
    return published_authority_operation().snapshot("303", filing_year=2025, period="1T").revision


def _recargo_invoice(invoice_number: str, *, issued_at: date, taxable_base: Decimal) -> Invoice:
    """A repercutido sale to a recargo-regime retailer: cuota plus surcharge."""
    iva_amount = (taxable_base * Decimal("0.21")).quantize(Decimal("0.01"))
    recargo_amount = (taxable_base * Decimal("0.052")).quantize(Decimal("0.01"))
    line = InvoiceLine(
        description="Venta a minorista en recargo",
        quantity=Decimal("1"),
        unit_price=taxable_base,
        subtotal=taxable_base,
        iva_rate=IvaRate.from_registry("RATE_21"),
        iva_amount=iva_amount,
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET_ID,
            "kind": CatalogueInvoiceKind.ISSUED,
            "invoice_number": invoice_number,
            "issued_at": issued_at,
            "counterparty_name": "Minorista Recargo SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "iva_category": "domestic_general",
            "base_total": taxable_base,
            "iva_total": iva_amount,
            "recargo_amount": recargo_amount,
            "grand_total": taxable_base + iva_amount + recargo_amount,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
        },
    )


def test_an_invoice_recargo_is_declared_though_the_ledger_carries_none(
    secure_objects: SecureObjectRepository,
) -> None:
    """The issued invoice's recargo de equivalencia reaches its 303 casilla with no ledger row.

    A supplier to a recargo-regime retailer charges it ON TOP of the cuota (LIVA
    art. 161), so it is money owed. The invoice is the IVA source: its recargo is
    declared from the invoice itself, under the rate of the line that bears it,
    whether or not any movement records it.
    """
    revision = _m303_revision()
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    invoice_repo.save(
        build_invoice_catalogue(
            (_recargo_invoice("RECARGO-1T", issued_at=date(2025, 2, 10), taxable_base=Decimal("10000.00")),),
        ),
        operation=pinned_operation_for_tests(),
    )

    with bundled_indexed_authority().operation() as operation:
        resolution = LedgerIvaAggregationSourceResolver(
            transaction_repository=tx_repo,
            invoice_repository=invoice_repo,
            objects=secure_objects,
        ).resolve(
            CalculationSourceContext(
                bucket_id=_BUCKET_ID,
                modelo="303",
                filing_year=2025,
                period=Period.from_year_and_code(2025, "1T"),
                revision=revision,
                operation=operation,
            ),
        )

    assert resolution.binding_values["modelo-303-recargo-equivalencia-general-cuota"] == Decimal("520.00")


def _line(description: str, taxable_base: Decimal, rate_code: str, percent: str) -> InvoiceLine:
    return InvoiceLine(
        description=description,
        quantity=Decimal("1"),
        unit_price=taxable_base,
        subtotal=taxable_base,
        iva_rate=IvaRate.from_registry(rate_code),
        iva_amount=(taxable_base * Decimal(percent)).quantize(Decimal("0.01")),
    )


def test_an_issued_invoice_with_two_rates_is_one_record_the_resolution_rests_on(
    secure_objects: SecureObjectRepository,
) -> None:
    """Each rate of a two-rate issued invoice reaches its casilla, and the invoice is named once.

    The invoice yields one observation per line; naming it once per line made
    the resolution's provenance ambiguous, so the calculation refused.
    """
    year = filing_year_envelope().horizon
    period = Period.from_year_and_code(year, "1T")
    revision = published_authority_operation().snapshot("303", filing_year=year, period="1T").revision
    lines = (
        _line("Servicio general", Decimal("100.00"), "RATE_21", "0.21"),
        _line("Servicio reducido", Decimal("50.00"), "RATE_10", "0.10"),
    )
    base_total = sum((line.subtotal for line in lines), Decimal("0"))
    iva_total = sum((line.iva_amount for line in lines), Decimal("0"))
    invoice = Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET_ID,
            "kind": CatalogueInvoiceKind.ISSUED,
            "invoice_number": "MULTIRATE-1T",
            "issued_at": period.start_date,
            "counterparty_name": "Cliente Dos Tipos SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "iva_category": "domestic_general",
            "base_total": base_total,
            "iva_total": iva_total,
            "grand_total": base_total + iva_total,
            "currency": "EUR",
            "lines": lines,
            "payment_status": PaymentStatus.PAID,
        },
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=secure_objects)
    invoice_repo.save(build_invoice_catalogue((invoice,)), operation=pinned_operation_for_tests())

    with bundled_indexed_authority().operation() as operation:
        resolution = LedgerIvaAggregationSourceResolver(
            transaction_repository=tx_repo,
            invoice_repository=invoice_repo,
            objects=secure_objects,
        ).resolve(
            CalculationSourceContext(
                bucket_id=_BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=period,
                revision=revision,
                operation=operation,
            ),
        )

    assert resolution.binding_values["modelo-303-iva-repercutido-general-cuota"] == Decimal("21.00")
    assert resolution.binding_values["modelo-303-iva-repercutido-reducido-cuota"] == Decimal("5.00")
    named = [row.source_ref for row in resolution.provenance if row.source_ref.startswith("invoice:")]
    assert len(named) == 1
