"""A minimal issued consulting invoice for the invoice catalogue persistence suites."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from .....domain.calculations.registry.authority import bundled_indexed_authority
from .....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from .....domain.invoices.enums import IvaRate, PaymentStatus
from .....domain.invoices.models import Invoice, load_invoice, load_invoice_line
from .....domain.iva.schema import InvoiceKind


def _resolve_authority(authority: GovernedFactSource | None) -> GovernedFactSource | None:
    return authority


def issued_consulting_invoice(
    invoice_number: str,
    *,
    iva_rate: IvaRate,
    bucket_id: str | None = None,
    authority: GovernedFactSource | None = None,
) -> Invoice:
    """Build one issued 100.00 EUR invoice at 21 percent; ``bucket_id`` attributes it to a bucket when given."""
    if authority is None:
        with bundled_indexed_authority().operation() as active:
            return issued_consulting_invoice(
                invoice_number,
                iva_rate=iva_rate,
                bucket_id=bucket_id,
                authority=active,
            )
    line = load_invoice_line(
        {
            "description": "Consultoría",
            "quantity": Decimal("1"),
            "unit_price": Decimal("100.00"),
            "subtotal": Decimal("100.00"),
            "iva_rate": iva_rate,
            "iva_amount": Decimal("21.00"),
        },
        authority=authority,
    )
    return load_invoice(
        {
            "kind": InvoiceKind.ISSUED,
            "invoice_number": invoice_number,
            "issued_at": date(2026, 4, 1),
            "counterparty_name": "Cliente SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "iva_category": "domestic_general",
            "base_total": Decimal("100.00"),
            "iva_total": Decimal("21.00"),
            "grand_total": Decimal("121.00"),
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PENDING,
            "linked_transaction_ids": (),
            **({} if bucket_id is None else {"bucket_id": bucket_id}),
        },
        authority=authority,
    )


def paid_servicios_invoice(
    invoice_number: str,
    *,
    issued_at: date,
    notes: str | None = None,
    authority: GovernedFactSource | None = None,
) -> Invoice:
    """Build one issued, paid 100.00 EUR "Servicios" invoice at the registry's 21 percent rate."""
    if authority is None:
        with bundled_indexed_authority().operation() as active:
            return paid_servicios_invoice(
                invoice_number,
                issued_at=issued_at,
                notes=notes,
                authority=active,
            )
    return load_invoice(
        {
            "kind": InvoiceKind.ISSUED,
            "invoice_number": invoice_number,
            "issued_at": issued_at,
            "counterparty_name": "Cliente SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "iva_category": "domestic_general",
            "base_total": Decimal("100.00"),
            "iva_total": Decimal("21.00"),
            "grand_total": Decimal("121.00"),
            "currency": "EUR",
            "payment_status": PaymentStatus.PAID,
            **({} if notes is None else {"notes": notes}),
            "lines": (
                load_invoice_line(
                    {
                        "description": "Servicios",
                        "quantity": Decimal("1"),
                        "unit_price": Decimal("100.00"),
                        "subtotal": Decimal("100.00"),
                        "iva_rate": IvaRate.from_registry("RATE_21"),
                        "iva_amount": Decimal("21.00"),
                    },
                    authority=authority,
                ),
            ),
        },
        authority=authority,
    )
