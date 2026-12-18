"""The ledger export file: the grid's words in the person's language, and no internal identifier."""

from __future__ import annotations

import csv
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO, StringIO

import pytest
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.actions_manual import link_manual_transaction_invoice
from cadrumo.application.ledger.models import (
    LedgerExportCommand,
    LedgerExportResult,
    ManualLedgerTransactionCommand,
)
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.currency.models import EurRateLookup, EurRateLookupStatus
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.own_accounts import own_account_id_for

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import latest_period_end
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, purchase_invoice, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NBSP = "\u00a0"


class _HalfEuroRate:
    """A synthetic reference rate: one unit of any currency is half a euro."""

    rate_source_id = "synthetic-reference"

    def lookup_eur_rate(self, currency: str, rate_date: date) -> EurRateLookup:
        del currency
        return EurRateLookup(
            status=EurRateLookupStatus.FOUND,
            rate_date=rate_date,
            source=self.rate_source_id,
            rate=Decimal("0.5"),
            observation_date=rate_date,
        )


def _export(
    secure_objects: SecureObjectRepository,
    *,
    export_format: ExportSerializationFormat = ExportSerializationFormat.CSV,
    language: OutputLanguage = OutputLanguage.ES,
    include_inactive: bool = False,
    with_foreign_row: bool = False,
    with_dash_row: bool = False,
    sale_own_account_id: str | None = None,
    own_account_labels: Mapping[str, str] | None = None,
    operation: PinnedAuthorityOperation,
) -> tuple[LedgerExportResult, str, str]:
    """Store a linked purchase, a sale and a fee naming no counterparty, then export them.

    ``with_foreign_row`` adds a 100 USD subscription after the fee, converted at
    half a euro per dollar. ``with_dash_row`` adds a movement whose whole
    description is ``-``. ``sale_own_account_id`` binds the sale to that own
    account, and ``own_account_labels`` is the register the export reads. Returns the result and the purchase's and the sale's ids.
    """
    transaction_repository, event_repository = repositories(secure_objects)
    day = latest_period_end() - timedelta(days=40)
    invoice = purchase_invoice()
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        ports.invoice_repository.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)
        purchase = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=day,
                amount=Decimal("1234.5"),
                direction=TransactionDirection.OUTGOING,
                description="=SUM(A1:A9) material",
                business_classification=BusinessClassification.BUSINESS,
                category_id="gastos_bancarios",
                taxable_base=Decimal("1020.25"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("214.25"),
                iva_category=IvaCategory("domestic_general"),
                idempotency_key="readable-purchase",
            ),
            ports=ports,
            occurred_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
            operation=operation,
        ).transaction.transaction_id
        link_manual_transaction_invoice(
            bucket_id=BUCKET_ID,
            transaction_id=purchase,
            invoice_id=invoice.invoice_id,
            ports=ports,
            operation=operation,
        )
        sale = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=day + timedelta(days=1),
                amount=Decimal("250"),
                direction=TransactionDirection.INCOMING,
                description="cobro cliente",
                counterparty="Cliente Sintético SL",
                business_classification=BusinessClassification.BUSINESS,
                taxable_base=Decimal("206.61"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("43.39"),
                iva_category=IvaCategory("domestic_general"),
                counterparty_country="ES",
                own_account_id=sale_own_account_id,
                idempotency_key="readable-sale",
            ),
            ports=ports,
            occurred_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
            operation=operation,
        ).transaction.transaction_id
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=day + timedelta(days=2),
                amount=Decimal("12"),
                direction=TransactionDirection.OUTGOING,
                description="comisión mantenimiento",
                business_classification=BusinessClassification.BUSINESS,
                idempotency_key="readable-fee",
            ),
            ports=ports,
            occurred_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
            operation=operation,
        )
        if with_dash_row:
            create_manual_transaction(
                ManualLedgerTransactionCommand(
                    bucket_id=BUCKET_ID,
                    booked_date=day + timedelta(days=4),
                    amount=Decimal("3"),
                    direction=TransactionDirection.OUTGOING,
                    description="-",
                    business_classification=BusinessClassification.BUSINESS,
                    idempotency_key="readable-dash",
                ),
                ports=ports,
                occurred_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                operation=operation,
            )
        if with_foreign_row:
            create_manual_transaction(
                ManualLedgerTransactionCommand(
                    bucket_id=BUCKET_ID,
                    booked_date=day + timedelta(days=3),
                    amount=Decimal("100"),
                    currency="USD",
                    direction=TransactionDirection.OUTGOING,
                    description="suscripción software",
                    business_classification=BusinessClassification.BUSINESS,
                    idempotency_key="readable-foreign",
                ),
                ports=ports,
                occurred_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                currency_normalizer=CurrencyNormalizationService(rate_provider=_HalfEuroRate()),
                operation=operation,
            )
        with validating_governed_facts(ports.operation):
            result = export_ledger_transactions(
                LedgerExportCommand(
                    every_period=True,
                    bucket_id=BUCKET_ID,
                    export_format=export_format,
                    language=language,
                    include_inactive=include_inactive,
                ),
                transaction_repository=transaction_repository,
                ledger_state=transaction_repository,
                bucket_event_repository=event_repository,
                invoices=ports.invoice_repository.load(operation=ports.operation).invoices,
                own_account_labels=own_account_labels,
                operation=ports.operation,
            )
    return result, purchase, sale


def _csv_rows(result: LedgerExportResult) -> list[dict[str, str]]:
    return list(csv.DictReader(StringIO(result.payload.decode("utf-8-sig")), delimiter=";"))


def test_the_export_heads_and_words_each_column_as_the_grid_does_in_spanish(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, operation=pinned_operation_for_tests())

    assert result.fieldnames == (
        "Fecha",
        "Descripción",
        "Cuenta",
        "Contraparte",
        "NIF",
        "País de la contraparte",
        "Jurisdicción de origen",
        "Sentido",
        "Importe",
        "Moneda",
        "Clasificación",
        "Categoría",
        "Categoría de IRPF",
        "Categoría de IVA",
        "Base imponible",
        "Tipo de IVA",
        "Cuota de IVA",
        "Factura",
        "Fecha de la operación",
        "Fecha de devengo (Renta)",
        "Notas",
    )
    purchase, sale, _ = _csv_rows(result)
    assert purchase["Sentido"] == "Salida"
    assert sale["Sentido"] == "Entrada"
    assert purchase["Importe"] == "1.234,50"
    assert sale["Importe"] == "250,00"
    assert sale["Base imponible"] == "206,61"
    assert sale["Tipo de IVA"] == f"21{_NBSP}%"
    assert sale["Cuota de IVA"] == "43,39"
    assert sale["Categoría de IVA"] == "Tipo general"
    assert sale["País de la contraparte"] == "ES"
    assert purchase["Clasificación"] == "Empresarial"
    assert purchase["Categoría"] == "Gastos bancarios"
    assert purchase["Moneda"] == "EUR"


def test_the_export_names_the_linked_invoice_by_number_with_its_counterparty_and_nif(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, operation=pinned_operation_for_tests())

    invoice = purchase_invoice()
    purchase, sale, _ = _csv_rows(result)
    assert purchase["Factura"] == invoice.invoice_number
    assert purchase["Contraparte"] == invoice.counterparty_name
    assert purchase["NIF"] == invoice.counterparty_tax_id
    assert sale["Factura"] == ""
    assert sale["NIF"] == ""
    assert sale["Contraparte"] == "Cliente Sintético SL"


def test_a_movement_that_pays_an_invoice_states_the_invoices_iva_not_its_own(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, operation=pinned_operation_for_tests())

    # The invoice is one 100.00 line at the 21 % slot with a 21.00 cuota, from a
    # Spanish supplier, and declares no IVA category; the movement's own 1,020.25
    # and 214.25 are what no calculation reads.
    purchase, *_ = _csv_rows(result)
    assert purchase["Base imponible"] == "100,00"
    assert purchase["Tipo de IVA"] == f"21{_NBSP}%"
    assert purchase["Cuota de IVA"] == "21,00"
    assert purchase["País de la contraparte"] == "ES"
    assert purchase["Categoría de IVA"] == ""


def test_a_value_the_movement_does_not_state_is_a_blank_cell(secure_objects: SecureObjectRepository) -> None:
    result, _, _ = _export(secure_objects, operation=pinned_operation_for_tests())

    *_, fee = _csv_rows(result)
    assert fee["Contraparte"] == ""
    assert fee["Factura"] == ""
    assert fee["Base imponible"] == ""


def test_the_eur_value_column_appears_with_a_foreign_movement_and_holds_every_rows_euros(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, with_foreign_row=True, operation=pinned_operation_for_tests())

    assert "Valor en EUR" in result.fieldnames
    purchase, sale, fee, subscription = _csv_rows(result)
    assert subscription["Moneda"] == "USD"
    assert subscription["Importe"] == "100,00"
    assert subscription["Valor en EUR"] == "50,00"
    assert [row["Valor en EUR"] for row in (purchase, sale, fee)] == ["1.234,50", "250,00", "12,00"]


def test_the_export_carries_no_internal_identifier(secure_objects: SecureObjectRepository) -> None:
    result, purchase, sale = _export(secure_objects, operation=pinned_operation_for_tests())

    text = result.payload.decode("utf-8-sig")
    for internal in (BUCKET_ID, purchase, sale, purchase_invoice().invoice_id, "aeat app ledger"):
        assert internal not in text
    assert "ACTIVE" not in text
    assert "OUTGOING" not in text


def test_the_export_writes_a_formula_looking_cell_as_inert_text(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, operation=pinned_operation_for_tests())

    purchase, *_ = _csv_rows(result)
    assert purchase["Descripción"] == "'=SUM(A1:A9) material"


def test_a_description_that_is_only_a_dash_is_written_with_the_leading_apostrophe(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, with_dash_row=True, operation=pinned_operation_for_tests())

    *_, dash = _csv_rows(result)
    assert dash["Descripción"] == "'-"
    assert dash["Importe"] == "3,00"


def test_the_export_names_a_movements_own_account_by_its_label_never_its_identity(
    secure_objects: SecureObjectRepository,
) -> None:
    account_id = own_account_id_for(1)
    result, purchase, sale = _export(
        secure_objects,
        sale_own_account_id=account_id,
        own_account_labels={account_id: "Cuenta N26"},
        operation=pinned_operation_for_tests(),
    )

    purchase_row, sale_row, fee_row = _csv_rows(result)
    assert (purchase_row["Cuenta"], sale_row["Cuenta"], fee_row["Cuenta"]) == ("", "Cuenta N26", "")
    assert account_id not in result.payload.decode("utf-8-sig")
    reported = {row.transaction_id: row.own_account_label for row in result.rows}
    assert reported[sale] == "Cuenta N26"
    assert reported[purchase] == ""


def test_a_movement_whose_own_account_the_register_no_longer_holds_has_a_blank_account_cell(
    secure_objects: SecureObjectRepository,
) -> None:
    account_id = own_account_id_for(1)
    result, _, _ = _export(
        secure_objects,
        sale_own_account_id=account_id,
        own_account_labels={},
        operation=pinned_operation_for_tests(),
    )

    assert {row["Cuenta"] for row in _csv_rows(result)} == {""}
    assert account_id not in result.payload.decode("utf-8-sig")


def test_the_export_is_written_in_the_requested_language(secure_objects: SecureObjectRepository) -> None:
    result, _, _ = _export(secure_objects, language=OutputLanguage.EN, operation=pinned_operation_for_tests())

    purchase, *_ = _csv_rows(result)
    assert purchase["Amount"] == "1,234.50"
    assert purchase["Direction"] == "Out"


def test_the_export_says_each_rows_state_only_when_it_takes_inactive_rows(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(secure_objects, include_inactive=True, operation=pinned_operation_for_tests())

    assert "Situación" in result.fieldnames
    assert {row["Situación"] for row in _csv_rows(result)} == {"Activo"}


def test_the_exported_workbook_keeps_figures_as_numbers_and_dates_as_dates(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(
        secure_objects, export_format=ExportSerializationFormat.XLSX, operation=pinned_operation_for_tests()
    )

    workbook = load_workbook(BytesIO(result.payload))
    sheet = workbook.active
    assert sheet is not None
    assert sheet.title == "Movimientos"
    headings = [cell.value for cell in sheet[1]]
    assert tuple(headings) == result.fieldnames

    def cell(heading: str):
        return sheet.cell(row=2, column=headings.index(heading) + 1)

    assert cell("Importe").data_type == "n"
    assert Decimal(str(cell("Importe").value)) == Decimal("1234.5")
    assert cell("Importe").number_format == "[$-C0A]#,##0.00"
    # The purchase pays its invoice, so the cuota is the invoice's 21.00, not the movement's own 214.25.
    assert Decimal(str(cell("Cuota de IVA").value)) == Decimal("21")
    assert cell("Fecha").is_date
    assert cell("Fecha").number_format == "dd/mm/yyyy"
    assert cell("Fecha").value.date() == latest_period_end() - timedelta(days=40)
    assert cell("Sentido").value == "Salida"


def test_the_exported_workbook_fits_each_column_and_keeps_the_headings_in_view(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(
        secure_objects, export_format=ExportSerializationFormat.XLSX, operation=pinned_operation_for_tests()
    )

    sheet = load_workbook(BytesIO(result.payload)).active
    assert sheet is not None
    assert sheet.freeze_panes == "A2"
    widths = {
        heading.value: sheet.column_dimensions[get_column_letter(index)].width
        for index, heading in enumerate(sheet[1], start=1)
    }
    # "comisión mantenimiento" is the longest description: 22 characters and two of margin.
    assert widths["Descripción"] == 24
    # "Fecha de devengo (Renta)" is a longer heading than any date under it.
    assert widths["Fecha de devengo (Renta)"] == 26


def test_the_exported_workbook_keeps_formula_text_as_written_behind_a_quote_prefix(
    secure_objects: SecureObjectRepository,
) -> None:
    result, _, _ = _export(
        secure_objects, export_format=ExportSerializationFormat.XLSX, operation=pinned_operation_for_tests()
    )

    sheet = load_workbook(BytesIO(result.payload)).active
    assert sheet is not None
    headings = [cell.value for cell in sheet[1]]
    description = sheet.cell(row=2, column=headings.index("Descripción") + 1)
    amount = sheet.cell(row=2, column=headings.index("Importe") + 1)
    assert description.value == "=SUM(A1:A9) material"
    assert description.data_type == "s"
    assert description.quotePrefix
    assert not amount.quotePrefix


def test_the_report_on_the_machine_keeps_the_same_movements_the_file_writes(
    secure_objects: SecureObjectRepository,
) -> None:
    readable, _, _ = _export(secure_objects, operation=pinned_operation_for_tests())

    assert readable.row_count == len(readable.rows) == 3
    assert [row.description for row in readable.rows] == [
        "=SUM(A1:A9) material",
        "cobro cliente",
        "comisión mantenimiento",
    ]
    assert date.fromisoformat(readable.rows[0].effective_date) < date.fromisoformat(readable.rows[1].effective_date)
