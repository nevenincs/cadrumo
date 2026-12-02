"""The invoice detail says what its linked movements pay and the status that supports, beside the stored one."""

from __future__ import annotations

from decimal import Decimal
from typing import cast

import pytest
from textual.widgets import Static

from .....application.invoices.catalogue_read_projection import (
    CatalogueInvoiceSnapshot,
    InvoiceLinkedPaymentSnapshot,
)
from .....core.config import override_settings
from .....core.i18n.render import lookup_translation, tr
from .....domain.invoices.enums import PaymentStatus
from .....domain.iva.schema import InvoiceKind
from ...tests.settling import settle_until
from ..controller import LedgerWorkspaceController
from ..entries_common import entry_amount_words
from ..invoice_detail import LedgerInvoiceDetailScreen
from ..models import LedgerRecordDoorsV1
from ..workspace_injection import LedgerWorkspaceInjection
from .invoices_fixtures import MemoryRecordDoors, invoice_snapshot
from .workspace_fixtures import WorkspaceHostApp, ledger_context, ledger_projection, ledger_review_action


def _eur(amount: str) -> str:
    """Money as the TUI writes it in the setting's language, through its one money owner."""
    return entry_amount_words(Decimal(amount), "EUR")


pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("operation")]


def _paid_by_link(
    invoice: CatalogueInvoiceSnapshot, covered: str, coverage: str, offer: PaymentStatus | None
) -> CatalogueInvoiceSnapshot:
    payment = InvoiceLinkedPaymentSnapshot.model_validate(
        {"covered": {"decimal": covered}, "coverage": coverage, "offer": offer, "movements": (), "missing": ()}
    )
    return invoice.model_copy(update={"linked_payment": payment})


async def _rendered(invoice: CatalogueInvoiceSnapshot) -> str:
    doors = MemoryRecordDoors((invoice,))
    controller = LedgerWorkspaceController(
        ledger_context(),
        ledger_projection(),
        LedgerWorkspaceInjection(review_action=ledger_review_action(), record_doors=cast(LedgerRecordDoorsV1, doors)),
    )
    screen = LedgerInvoiceDetailScreen(controller, cast(LedgerRecordDoorsV1, doors), invoice.invoice_id)
    async with WorkspaceHostApp(screen).run_test(size=(120, 55)) as pilot:
        detail = screen.query_one("#ledger-record-detail", Static)
        await settle_until(pilot, lambda: invoice.invoice_number in str(detail.render()), "the invoice detail")
        return str(detail.render())


@pytest.mark.asyncio
async def test_a_whole_payment_by_link_is_told_with_the_status_it_supports() -> None:
    invoice = _paid_by_link(
        invoice_snapshot(kind=InvoiceKind.ISSUED, linked=("a" * 64,)), "121.00", "whole", PaymentStatus.PAID
    )
    with override_settings(cadrumo_output_language="en"):
        rendered = await _rendered(invoice)
        assert tr("tui.ledger.invoice.summary.linked_payment.whole", covered=_eur("121.00")) in rendered
        assert (
            tr("tui.ledger.invoice.summary.linked_payment.offer", status=tr("tui.ledger.records.payment_status.paid"))
            in rendered
        )


@pytest.mark.asyncio
async def test_a_partial_payment_is_told_and_a_hand_set_status_is_offered_nothing() -> None:
    invoice = _paid_by_link(invoice_snapshot(kind=InvoiceKind.ISSUED, linked=("a" * 64,)), "50.00", "partial", None)
    with override_settings(cadrumo_output_language="en"):
        rendered = await _rendered(invoice.model_copy(update={"payment_status": PaymentStatus.PAID}))
        assert (
            tr(
                "tui.ledger.invoice.summary.linked_payment.partial",
                covered=_eur("50.00"),
                settlement=_eur("121.00"),
            )
            in rendered
        )
        offer = lookup_translation("tui.ledger.invoice.summary.linked_payment.offer", locale="en")
        assert offer is not None
        assert offer.split("{status}")[0] not in rendered


@pytest.mark.asyncio
async def test_an_invoice_no_link_pays_shows_no_payment_row() -> None:
    with override_settings(cadrumo_output_language="en"):
        rendered = await _rendered(_paid_by_link(invoice_snapshot(), "0.00", "none", None))
        for coverage in ("partial", "whole", "exceeds"):
            words = lookup_translation(f"tui.ledger.invoice.summary.linked_payment.{coverage}", locale="en")
            assert words is not None
            assert words.split("{")[0] not in rendered
