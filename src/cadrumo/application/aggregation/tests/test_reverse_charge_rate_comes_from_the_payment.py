"""A reverse charge the supplier invoices without IVA is declared at the rate its payment records.

The supplier charges nothing, so the document states no rate and no cuota, and
the recipient owes the cuota all the same (LIVA art. 84.Uno.2.º). The filer
records the rate of the operation on the payment. The pair used to read as
contradictory, or as an invoice with nothing to declare, so casillas 10 to 13,
36 and 37 stayed empty. The invoice keeps what the document says; with no rate
recorded anywhere, the purchase is left out and named, and no rate is assumed.

Oracle: 1.000,00 at 21 % self-assesses 210,00 and at 10 % self-assesses 100,00,
and an ordinary current purchase deducts the same amount.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.enums import InvoiceClass, PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...ledger.tests.held_transaction_catalogue import HeldTransactionCatalogue
from ..contradicted_payments import ContradictedPayment
from ..invoice_iva_source import InvoiceIvaFindingReason, PeriodInvoiceIvaSide, period_invoice_iva_side
from ..iva_ledger_apportionment import resolve_iva_ledger_binding_values
from .ledger_source_mesh_support import machine_acquisition_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET_ID = "31531531-5315-4315-8315-315315315315"
_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("1000.00")
_SERVICE = "intra_community_service_acquisition_reverse_charge"
_GOODS = "intra_community_acquisition_reverse_charge"
_OTHER = "domestic_reverse_charge"

_INTRA_EU = "modelo-303-iva-autorepercutido-intracomunitaria"
_INTERIOR = "modelo-303-iva-autorepercutido-interior"


def _payment(year: int, *, rate: str | None, base: Decimal | None = None, provider_id: str = "isp") -> Transaction:
    cuota = None if rate is None or base is None else base * Decimal(rate)
    return machine_acquisition_transaction("software", provider_id=provider_id, amount=_BASE, year=year).model_copy(
        update={"taxable_base": base, "iva_rate": None if rate is None else Decimal(rate), "iva_amount": cuota}
    )


def _invoice(
    year: int,
    category: str,
    *,
    paid_by: tuple[Transaction, ...] = (),
    base: Decimal = _BASE,
    slot: str = "RATE_0",
    currency: str = "EUR",
) -> Invoice:
    country, tax_id = ("US", "US123456789") if category == _OTHER else ("DE", "DE123456789")
    foreign = (
        {} if currency == "EUR" else {"fx_rate": "0.90", "fx_rate_date": date(year, 5, 12), "fx_rate_source": "ecb"}
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET_ID,
            "kind": InvoiceKind.RECEIVED,
            "invoice_number": "INV-ISP-1",
            "issued_at": date(year, 5, 12),
            "counterparty_name": "Example Supplier",
            "counterparty_tax_id": tax_id,
            "counterparty_country": country,
            "base_total": base,
            "iva_total": "0.00",
            "grand_total": base,
            "currency": currency,
            "lines": (
                {
                    "description": "Suscripción",
                    "quantity": "1",
                    "unit_price": base,
                    "subtotal": base,
                    "iva_rate": slot,
                    "iva_amount": "0.00",
                },
            ),
            "payment_status": PaymentStatus.PAID,
            "iva_category": IvaCategory(category),
            "linked_transaction_ids": tuple(movement.transaction_id for movement in paid_by),
            **foreign,
        }
    )


def _side(
    year: int, invoice: Invoice, movements: tuple[Transaction, ...], operation: PinnedAuthorityOperation
) -> PeriodInvoiceIvaSide:
    window = TransactionCatalogue.from_transactions(movements, authority=operation)
    return period_invoice_iva_side(
        (invoice,),
        bucket_id=_BUCKET_ID,
        period=Period.from_year_and_code(year, "2T"),
        window=window,
        repository=HeldTransactionCatalogue(window),
        operation=operation,
    )


def _declared(side: PeriodInvoiceIvaSide, year: int, operation: PinnedAuthorityOperation) -> dict[str, Decimal]:
    revision = published_snapshot("303", filing_year=year, period="2T").revision
    resolved = resolve_iva_ledger_binding_values(revision, side.source.observations, operation=operation)
    # The unsplit cuota restates the accrued one, for the total that adds them up.
    return {str(key): value for key, value in resolved.items() if value and str(key) != f"{_INTRA_EU}-cuota"}


def _boxes(prefix: str, base: str, cuota: str) -> dict[str, Decimal]:
    return {
        f"{prefix}-devengado-base": Decimal(base),
        f"{prefix}-devengado-cuota": Decimal(cuota),
        f"{prefix}-deducible-base": Decimal(base),
        f"{prefix}-deducible-cuota": Decimal(cuota),
    }


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize(("category", "prefix"), [(_SERVICE, _INTRA_EU), (_GOODS, _INTRA_EU), (_OTHER, _INTERIOR)])
@pytest.mark.parametrize(("rate", "cuota"), [("0.21", "210.00"), ("0.10", "100.00")])
def test_the_cuota_is_self_assessed_and_deducted_at_the_rate_the_payment_records(
    year: int, category: str, prefix: str, rate: str, cuota: str, operation: PinnedAuthorityOperation
) -> None:
    payment = _payment(year, rate=rate, base=_BASE)
    invoice = _invoice(year, category, paid_by=(payment,))

    side = _side(year, invoice, (payment,), operation)

    assert side.contradicted == ()
    assert side.source.findings == ()
    assert side.source.screen.reverse_charge_underivable == ()
    assert _declared(side, year, operation) == _boxes(prefix, "1000.00", cuota)
    assert (invoice.iva_total, invoice.lines[0].iva_amount) == (Decimal("0.00"), Decimal("0.00"))


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("category", [_SERVICE, _OTHER])
def test_with_no_rate_recorded_the_purchase_is_left_out_and_named(
    year: int, category: str, operation: PinnedAuthorityOperation
) -> None:
    payment = _payment(year, rate=None)
    invoice = _invoice(year, category, paid_by=(payment,))

    side = _side(year, invoice, (payment,), operation)

    assert _declared(side, year, operation) == {}
    assert side.source.screen.reverse_charge_underivable == (invoice,)
    assert side.source.findings == ()


def test_a_rate_the_invoice_itself_states_governs(operation: PinnedAuthorityOperation) -> None:
    year = _YEARS[-1]
    payment = _payment(year, rate="0.21")
    invoice = _invoice(year, _SERVICE, paid_by=(payment,), slot="RATE_10")

    assert _declared(_side(year, invoice, (payment,), operation), year, operation) == _boxes(
        _INTRA_EU, "1000.00", "100.00"
    )


def test_payments_recording_different_rates_settle_none(operation: PinnedAuthorityOperation) -> None:
    year = _YEARS[-1]
    payments = (
        _payment(year, rate="0.21", provider_id="isp-a"),
        _payment(year, rate="0.10", provider_id="isp-b"),
    )
    invoice = _invoice(year, _SERVICE, paid_by=payments)

    side = _side(year, invoice, payments, operation)

    assert _declared(side, year, operation) == {}
    assert side.source.screen.reverse_charge_underivable == (invoice,)


def test_a_payment_with_another_base_still_contradicts_the_invoice(operation: PinnedAuthorityOperation) -> None:
    year = _YEARS[-1]
    payment = _payment(year, rate="0.21", base=Decimal("900.00"))
    invoice = _invoice(year, _SERVICE, paid_by=(payment,))

    side = _side(year, invoice, (payment,), operation)

    assert side.contradicted == (ContradictedPayment.of((invoice,), (payment,)),)
    assert _declared(side, year, operation) == {}


def test_a_foreign_invoice_is_self_assessed_in_euro(operation: PinnedAuthorityOperation) -> None:
    year = _YEARS[-1]
    payment = _payment(year, rate="0.21")
    invoice = _invoice(year, _OTHER, paid_by=(payment,), currency="USD")

    declared = _declared(_side(year, invoice, (payment,), operation), year, operation)

    assert declared == _boxes(_INTERIOR, "900.00", "189.00")


def test_an_intra_eu_purchase_at_the_escaso_valor_threshold_is_accrued_and_its_deduction_named(
    operation: PinnedAuthorityOperation,
) -> None:
    """It may be a bien de inversión (LIVA art. 108.Dos.5.º), which only the person can say."""
    year = _YEARS[-1]
    base = Decimal("4000.00")
    payment = _payment(year, rate="0.21", base=base)
    invoice = _invoice(year, _GOODS, paid_by=(payment,), base=base)

    side = _side(year, invoice, (payment,), operation)

    assert _declared(side, year, operation) == {
        f"{_INTRA_EU}-devengado-base": Decimal("4000.00"),
        f"{_INTRA_EU}-devengado-cuota": Decimal("840.00"),
    }
    assert [finding.reason for finding in side.source.findings] == [InvoiceIvaFindingReason.DEDUCTION_FAMILY_UNRESOLVED]
