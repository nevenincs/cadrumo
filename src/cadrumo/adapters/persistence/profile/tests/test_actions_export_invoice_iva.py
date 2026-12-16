"""The ledger export's IVA columns for movements that pay invoices.

The invoice is the IVA source and the movement its payment, so a paying
movement's row states the invoices' IVA. Each expected figure below is worked
by hand from the invoice lines the test writes, not read back from the code.
"""

from __future__ import annotations

import csv
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.models import LedgerExportCommand, ManualLedgerTransactionCommand
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import latest_period_end
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_NBSP = "\u00a0"


def _line(base: str, slot: str, cuota: str) -> InvoiceLine:
    return InvoiceLine(
        description="servicio",
        quantity=Decimal("1"),
        unit_price=Decimal(base),
        subtotal=Decimal(base),
        iva_rate=IvaRate.from_registry(slot),
        iva_amount=Decimal(cuota),
    )


def _invoice(
    number: str,
    *,
    kind: InvoiceKind,
    issued_at: date,
    lines: Sequence[InvoiceLine],
    category: str | None,
    linked: Sequence[str],
) -> Invoice:
    base = sum((line.subtotal for line in lines), Decimal("0"))
    cuota = sum((line.iva_amount for line in lines), Decimal("0"))
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": kind,
            "bucket_id": BUCKET_ID,
            "invoice_number": number,
            "issued_at": issued_at,
            "counterparty_name": "Contraparte Sintética SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": base,
            "iva_total": cuota,
            "grand_total": base + cuota,
            "currency": "EUR",
            "lines": tuple(lines),
            "payment_status": PaymentStatus.PAID,
            "iva_category": None if category is None else IvaCategory(category),
            "linked_transaction_ids": tuple(linked),
        },
    )


def _rows(secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> dict[str, dict[str, str]]:
    """Store five movements and three invoices, export them as CSV, and key the rows by description.

    - ``cobro E-1`` alone pays E-1, one 1,000.00 line at 21 % (cuota 210.00),
      and also records its own 1,100.00 at 10 % (110.00), which no calculation reads.
    - ``pago R-1 primera`` and ``pago R-1 segunda`` together pay R-1, one
      250.00 line at 21 % (cuota 52.50).
    - ``pago R-2`` alone pays R-2, a 100.00 line at 21 % (21.00) and a 50.00
      line at 10 % (5.00).
    - ``cobro E-2 y E-3`` alone pays E-2 (200.00 at 21 %, 42.00) and E-3
      (300.00 at 21 %, 63.00): 500.00 and 105.00 at one rate.
    - ``ticket`` pays no invoice and states its own 10.00 at 21 % (2.10).
    """
    transaction_repository, event_repository = repositories(secure_objects)
    day = latest_period_end() - timedelta(days=40)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:

        def movement(description: str, amount: str, direction: TransactionDirection, **facts: object) -> str:
            return create_manual_transaction(
                ManualLedgerTransactionCommand.model_validate(
                    {
                        "bucket_id": BUCKET_ID,
                        "booked_date": day,
                        "amount": Decimal(amount),
                        "direction": direction,
                        "description": description,
                        "business_classification": BusinessClassification.BUSINESS,
                        "idempotency_key": description,
                        **facts,
                    }
                ),
                ports=ports,
                occurred_at=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                operation=pinned_operation_for_tests(),
            ).transaction.transaction_id

        incoming, outgoing = TransactionDirection.INCOMING, TransactionDirection.OUTGOING
        e1 = movement(
            "cobro E-1",
            "1210",
            incoming,
            taxable_base=Decimal("1100"),
            iva_rate=Decimal("0.10"),
            iva_amount=Decimal("110"),
        )
        r1_first = movement("pago R-1 primera", "151.25", outgoing)
        r1_second = movement("pago R-1 segunda", "151.25", outgoing)
        r2 = movement("pago R-2", "176", outgoing)
        e2_e3 = movement("cobro E-2 y E-3", "605", incoming)
        movement(
            "ticket",
            "12.10",
            outgoing,
            taxable_base=Decimal("10"),
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("2.10"),
            iva_category=IvaCategory("domestic_general"),
        )
        issued, received = InvoiceKind.ISSUED, InvoiceKind.RECEIVED
        invoices = (
            _invoice(
                "E-1",
                kind=issued,
                issued_at=day,
                lines=(_line("1000", "RATE_21", "210"),),
                category="domestic_general",
                linked=(e1,),
            ),
            _invoice(
                "R-1",
                kind=received,
                issued_at=day,
                lines=(_line("250", "RATE_21", "52.50"),),
                category="domestic_general",
                linked=(r1_first, r1_second),
            ),
            _invoice(
                "R-2",
                kind=received,
                issued_at=day,
                lines=(_line("100", "RATE_21", "21"), _line("50", "RATE_10", "5")),
                category=None,
                linked=(r2,),
            ),
            _invoice(
                "E-2",
                kind=issued,
                issued_at=day,
                lines=(_line("200", "RATE_21", "42"),),
                category="domestic_general",
                linked=(e2_e3,),
            ),
            _invoice(
                "E-3",
                kind=issued,
                issued_at=day,
                lines=(_line("300", "RATE_21", "63"),),
                category="domestic_general",
                linked=(e2_e3,),
            ),
        )
        ports.invoice_repository.save(
            InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices}), operation=operation
        )
        with validating_governed_facts(ports.operation):
            result = export_ledger_transactions(
                LedgerExportCommand(
                    every_period=True,
                    bucket_id=BUCKET_ID,
                    export_format=ExportSerializationFormat.CSV,
                    language=OutputLanguage.ES,
                ),
                transaction_repository=transaction_repository,
                ledger_state=transaction_repository,
                bucket_event_repository=event_repository,
                invoices=ports.invoice_repository.load(operation=ports.operation).invoices,
                operation=ports.operation,
            )
    rows = csv.DictReader(StringIO(result.payload.decode("utf-8-sig")), delimiter=";")
    return {row["Descripción"]: row for row in rows}


def _iva(row: dict[str, str]) -> tuple[str, str, str, str, str]:
    return (
        row["Categoría de IVA"],
        row["Base imponible"],
        row["Tipo de IVA"],
        row["Cuota de IVA"],
        row["País de la contraparte"],
    )


def test_a_movement_paying_one_invoice_alone_states_that_invoices_iva(
    secure_objects: SecureObjectRepository,
) -> None:
    rows = _rows(secure_objects, operation=pinned_operation_for_tests())

    assert _iva(rows["cobro E-1"]) == ("Tipo general", "1.000,00", f"21{_NBSP}%", "210,00", "ES")


def test_a_movement_paying_several_invoices_at_one_rate_states_their_sum(
    secure_objects: SecureObjectRepository,
) -> None:
    rows = _rows(secure_objects, operation=pinned_operation_for_tests())

    assert _iva(rows["cobro E-2 y E-3"]) == ("Tipo general", "500,00", f"21{_NBSP}%", "105,00", "ES")


def test_an_invoice_paid_in_instalments_states_no_base_or_cuota_on_either_payment(
    secure_objects: SecureObjectRepository,
) -> None:
    rows = _rows(secure_objects, operation=pinned_operation_for_tests())

    # Writing R-1's 250.00 on both payments would sum to 500.00 in the column.
    for description in ("pago R-1 primera", "pago R-1 segunda"):
        assert _iva(rows[description]) == ("Tipo general", "", f"21{_NBSP}%", "", "ES")


def test_an_invoice_at_two_rates_states_no_single_rate_base_or_cuota(
    secure_objects: SecureObjectRepository,
) -> None:
    rows = _rows(secure_objects, operation=pinned_operation_for_tests())

    # R-2 declares no IVA category, so that cell is blank as well.
    assert _iva(rows["pago R-2"]) == ("", "", "", "", "ES")


def test_a_movement_paying_no_invoice_keeps_its_own_iva(secure_objects: SecureObjectRepository) -> None:
    rows = _rows(secure_objects, operation=pinned_operation_for_tests())

    assert _iva(rows["ticket"]) == ("Tipo general", "10,00", f"21{_NBSP}%", "2,10", "")
