"""CLI presentation of the exact-profile invoice worker's euro-rate result."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest
import typer

from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion

from ....adapters.outbound.fx.ecb_provider import EcbReferenceRateProvider
from ....adapters.outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from ....application.invoices.catalogue_add_contracts import (
    InvoiceAddResult,
)
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex
from ....core.json_contract import Notice, ResolvedNoticeAction
from ....core.operations import OperationEffect
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....tests.ecb_stub import ecb_csv_fetch
from .. import ledger_business_invoice_commands as handler

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]

_PROFILE = UUID("50505050-5050-4505-8505-505050505050")
# Both provider paths are deterministic and network-free. The USD test transport
# explicitly reports no observations; the EUR case does not need a conversion.
_OPERATION_ID = "e" * 64
_RATELESS_PROVIDER = EcbReferenceRateProvider(fetch=ecb_csv_fetch({}))


def _invoice(currency: str, invoice_number: str) -> Invoice:
    provider = _RATELESS_PROVIDER if currency == "USD" else recorded_ecb_rate_provider()
    with bundled_indexed_authority().operation():
        return build_catalogue_invoice(
            bucket_id=str(_PROFILE),
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Proveedor Exterior SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=invoice_number,
            issued_at=date(2026, 3, 16),
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("21"),
            currency=currency,
            rate_provider=provider,
        )


def _present_add_result(monkeypatch: pytest.MonkeyPatch, *, currency: str, invoice_number: str):
    invoice = _invoice(currency, invoice_number)
    added = InvoiceAddResult.created(
        _PROFILE,
        invoice=CatalogueInvoiceSnapshot.from_invoice(invoice, documents=InvoiceDocumentIndex.from_manifests(())),
        bucket_event_ids=("bucket-event",),
        euro_value_pending=invoice.euro_value_pending,
        simplificada_tax_id_advisory_required=False,
    )
    completion = RegisteredOperationCompletion(
        operation_id=_OPERATION_ID,
        projection=added,
        effect=OperationEffect.UPDATED,
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(handler, "active_bucket_id_or_refuse", lambda: str(_PROFILE))
    monkeypatch.setattr(handler, "add_invoice_catalogue", lambda *_args, **_kwargs: (completion, added))
    monkeypatch.setattr(handler, "emit_envelope", lambda *_args, **kwargs: captured.update(kwargs))

    handler.invoice_add(
        cast(typer.Context, cast(object, None)),
        kind=InvoiceKind.RECEIVED,
        counterparty_name="Proveedor Exterior SL",
        invoice_number=invoice_number,
        invoice_date="2026-03-16",
        taxable_base="100.00",
        country_code="ES",
        iva_rate="21",
        currency=currency,
        counterparty_nif="B00010157",
    )
    return captured


def test_a_foreign_invoice_recorded_without_a_rate_warns_at_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI surfaces the worker's pending-euro-value result as a notice."""
    captured = _present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-001")

    assert captured["command"] == "ledger.invoice.add"
    notices = cast(list[Notice], captured["notices"])
    assert "ledger.invoice.euro_rate_unavailable" in {notice.code for notice in notices}


def test_the_missing_rate_notice_opens_the_invoice_update_that_states_a_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The notice names no command in its words; its typed action is the way to state the rate."""
    captured = _present_add_result(monkeypatch, currency="USD", invoice_number="FX-NO-RATE-002")

    (notice,) = (
        notice
        for notice in cast(list[Notice], captured["notices"])
        if notice.code == "ledger.invoice.euro_rate_unavailable"
    )
    action = notice.action
    assert isinstance(action, ResolvedNoticeAction)
    assert notice.context is not None
    assert action.action.action_id == "operator.ledger.invoice.update.fx_rate"
    assert action.action.target_command_key == "ledger.invoice.update"
    assert {binding.argument_name: binding.value for binding in action.argument_bindings} == {
        "invoice_id": notice.context["invoice_id"]
    }


def test_a_euro_invoice_carries_no_rate_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI emits no missing-rate notice when the worker reports an EUR record."""
    captured = _present_add_result(monkeypatch, currency="EUR", invoice_number="FX-EURO-001")

    notices = cast(list[Notice], captured["notices"])
    assert "ledger.invoice.euro_rate_unavailable" not in {notice.code for notice in notices}
