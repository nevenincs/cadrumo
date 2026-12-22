"""An invoice whose IVA category is absent or unknown is counted under no regime and named.

The rate slot on a line cannot say which IVA territory the operation falls in:
21 % reads the same for a supply in the peninsula or Baleares and for one the
law places in Canarias, Ceuta or Melilla, where IVA does not apply. Reading a
category-less invoice as domestic therefore misplaces every Canarian, Ceutan
and Melillan operation while looking right for the majority. So the screen
declares such an invoice under no regime, and the period carries a blocking
finding that names it until the operator records its category.

Real-behaviour: real invoices through the real screen, period side and Modelo
303 binding resolver over the published authority, for every year of the
registry envelope. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource

from ....core.operator_action_enums import OperatorActionAxis
from ....core.period import Period
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.enums import InvoiceClass, PaymentStatus, resolve_iva_rate_token
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.models import TransactionCatalogue
from ...ledger.preflight import LedgerPreflightIssueReason
from ...ledger.tests.held_transaction_catalogue import HeldTransactionCatalogue
from ...state_projection_models import OPERATOR_ACTION_BY_MODELO_READINESS_LEDGER_ISSUE
from ..invoice_iva_source import InvoiceIvaFinding, InvoiceIvaFindingReason, period_invoice_iva_side
from ..iva_ledger_apportionment import resolve_iva_ledger_binding_values
from ..modelo_bindings_invoice_iva import ScreenedInvoiceIva, screened_invoice_iva_observations

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "43434343-4343-4343-8343-434343434343"
_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("1000.00")
_CUOTA = Decimal("210.00")


def _invoice(
    year: int,
    *,
    kind: InvoiceKind,
    iva_category: IvaCategory | None,
    counterparty: tuple[str, str] = ("Cliente Nacional SL", "B00015016"),
    authority: GovernedFactSource,
) -> Invoice:
    on = date(year, 5, 12)
    line = InvoiceLine(
        description="Servicio",
        quantity=Decimal("1"),
        unit_price=_BASE,
        subtotal=_BASE,
        iva_rate=resolve_iva_rate_token("RATE_21", on, authority=authority),
        iva_amount=_CUOTA,
    )
    name, tax_id = counterparty
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": _BUCKET_ID,
            "kind": kind,
            "invoice_number": f"F-{kind.value}-{'none' if iva_category is None else iva_category}",
            "issued_at": on,
            "counterparty_name": name,
            "counterparty_tax_id": tax_id,
            "counterparty_country": "ES",
            "base_total": _BASE,
            "iva_total": _CUOTA,
            "grand_total": _BASE + _CUOTA,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": iva_category,
        },
    )


def _period(year: int) -> Period:
    return Period.from_year_and_code(year, "2T")


def _screen(invoices: tuple[Invoice, ...], year: int) -> ScreenedInvoiceIva:
    with bundled_indexed_authority().operation() as operation:
        return screened_invoice_iva_observations(
            invoices, bucket_id=_BUCKET_ID, period=_period(year), linked_movements={}, operation=operation
        )


def _declared_values(screen: ScreenedInvoiceIva, year: int) -> dict[str, Decimal]:
    """The Modelo 303 binding values the screen's observations resolve to, zeros dropped."""
    revision = published_snapshot("303", filing_year=year, period="2T").revision
    with bundled_indexed_authority().operation() as operation:
        resolved = resolve_iva_ledger_binding_values(revision, screen.observations, operation=operation)
    return {str(key): value for key, value in resolved.items() if value}


def _findings(
    invoices: tuple[Invoice, ...], year: int, *, authority: GovernedFactSource
) -> tuple[InvoiceIvaFinding, ...]:
    window = TransactionCatalogue.from_transactions((), authority=authority)
    with bundled_indexed_authority().operation() as operation:
        side = period_invoice_iva_side(
            invoices,
            bucket_id=_BUCKET_ID,
            period=_period(year),
            window=window,
            repository=HeldTransactionCatalogue(window),
            operation=operation,
        )
    return side.source.findings


_UNRESOLVED = pytest.mark.parametrize("category", [None, IvaCategory("unknown")], ids=["absent", "unknown"])


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("kind", [InvoiceKind.ISSUED, InvoiceKind.RECEIVED])
@_UNRESOLVED
def test_an_invoice_with_no_category_declares_no_amount_and_is_named(
    year: int, kind: InvoiceKind, category: IvaCategory | None, operation: GovernedFactSource
) -> None:
    """The registry's ``unknown`` states no more than an absent category, so both are refused alike."""
    invoice = _invoice(year, kind=kind, iva_category=category, authority=operation)

    screened = _screen((invoice,), year)

    assert screened.observations == ()
    assert screened.invoice_ids == ()
    assert _declared_values(screened, year) == {}
    assert screened.iva_category_unresolved == (invoice,)
    assert _findings((invoice,), year, authority=operation) == (
        InvoiceIvaFinding(reason=InvoiceIvaFindingReason.IVA_CATEGORY_UNRESOLVED, invoice_id=invoice.invoice_id),
    )


@pytest.mark.parametrize("year", _YEARS)
def test_a_categorised_invoice_still_declares_its_base_and_cuota(year: int, operation: GovernedFactSource) -> None:
    """The control: the same sale with its category recorded reaches the rate rows unchanged."""
    invoice = _invoice(year, kind=InvoiceKind.ISSUED, iva_category=IvaCategory("domestic_general"), authority=operation)

    screened = _screen((invoice,), year)

    assert screened.invoice_ids == (invoice.invoice_id,)
    assert [(observation.base_amount, observation.iva_amount) for observation in screened.observations] == [
        (_BASE, _CUOTA)
    ]
    assert {_BASE, _CUOTA} <= set(_declared_values(screened, year).values())
    assert screened.iva_category_unresolved == ()
    assert _findings((invoice,), year, authority=operation) == ()


@pytest.mark.parametrize("year", _YEARS)
@_UNRESOLVED
def test_a_canarian_sale_with_no_category_is_not_read_as_a_peninsula_one(
    year: int, category: IvaCategory | None, operation: GovernedFactSource
) -> None:
    """A filer selling to a customer in Canarias: a bare Spanish NIF and a 21 % slot prove no territory.

    Before the fix this sale reached the Modelo 303 general boxes as a peninsula
    supply. The record states nothing that places it, so it reaches no box, and
    the finding sends the operator to the invoice; a sibling with its category
    recorded keeps declaring.
    """
    canarian = _invoice(
        year,
        kind=InvoiceKind.ISSUED,
        iva_category=category,
        counterparty=("Cliente Canario SL", "B35000009"),
        authority=operation,
    )
    domestic = _invoice(
        year, kind=InvoiceKind.ISSUED, iva_category=IvaCategory("domestic_general"), authority=operation
    )

    screened = _screen((canarian, domestic), year)

    assert screened.invoice_ids == (domestic.invoice_id,)
    assert screened.iva_category_unresolved == (canarian,)
    assert sum(observation.base_amount for observation in screened.observations) == _BASE
    assert _findings((canarian, domestic), year, authority=operation) == (
        InvoiceIvaFinding(reason=InvoiceIvaFindingReason.IVA_CATEGORY_UNRESOLVED, invoice_id=canarian.invoice_id),
    )


def test_the_ledger_reports_the_reason_calculation_refuses() -> None:
    reason = LedgerPreflightIssueReason.INVOICE_IVA_CATEGORY_UNRESOLVED

    assert reason.value == InvoiceIvaFindingReason.IVA_CATEGORY_UNRESOLVED.value
    assert OPERATOR_ACTION_BY_MODELO_READINESS_LEDGER_ISSUE[reason] is OperatorActionAxis.SUPPLY_MANUAL_INPUT
