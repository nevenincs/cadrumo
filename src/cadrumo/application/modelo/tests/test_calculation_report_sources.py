"""What a calculation report says it rests on: movements and invoices named in words, never by id.

The revision is the shared fixture revision with its ledger evidence and invoice
fingerprint replaced, so each case states exactly what a capture read. Expected
words are written out by hand in the report's language.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.enums import PaymentStatus
from ....domain.invoices.models import Invoice
from ....domain.invoices.tests.catalogue_support import consulting_invoice
from ....domain.modelos.calculation_revision import CalculationRevision
from ....domain.modelos.invoice_fingerprint import InvoiceFingerprintSnapshot, InvoiceRowFingerprint
from ....domain.modelos.ledger_filing_snapshot import LedgerEvidenceRow, LedgerFilingEvidence
from ..calculation_report_sources import calculation_report_sources
from .calculation_report_fixture import fixture_revision, fixture_snapshot, fixture_work_unit

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_NOW = datetime(_YEAR, 4, 20, 9, 30, tzinfo=UTC)
_MISSING_INVOICE_ID = "e" * 64
_NBSP = "\u00a0"


def _invoice(operation: PinnedAuthorityOperation) -> Invoice:
    with validating_governed_facts(operation):
        return consulting_invoice(payment_status=PaymentStatus.PAID, invoice_number="F-7", issued_at=date(_YEAR, 2, 3))


def _movement(invoice_id: str | None) -> LedgerEvidenceRow:
    return LedgerEvidenceRow(
        transaction_id="1" * 64,
        fingerprint="a" * 64,
        booked_date=f"{_YEAR}-02-10",
        amount=Decimal("121.00"),
        currency="EUR",
        direction="INCOMING",
        business_classification="BUSINESS",
        lifecycle_state="ACTIVE",
        counterparty="Banco origen",
        description="Cobro consultoría",
        invoice_id=invoice_id,
        legal_refs=("ley-37-1992:art-99",),
        source_refs=("test-calculation-report-sources",),
    )


def _revision(
    operation: PinnedAuthorityOperation,
    *,
    movements: tuple[LedgerEvidenceRow, ...] | None,
    invoice_ids: tuple[str, ...] | None,
) -> CalculationRevision:
    snapshot = fixture_snapshot(operation)
    revision = fixture_revision(snapshot, fixture_work_unit(snapshot))
    return revision.model_copy(
        update={
            "ledger_filing_evidence": (
                None
                if movements is None
                else LedgerFilingEvidence(snapshot_fingerprint="b" * 64, rows=movements, captured_at=_NOW)
            ),
            "invoice_fingerprint": (
                None
                if invoice_ids is None
                else InvoiceFingerprintSnapshot(
                    rows=tuple(
                        InvoiceRowFingerprint(invoice_id=invoice_id, fingerprint="d" * 64)
                        for invoice_id in sorted(invoice_ids)
                    ),
                    snapshot_fingerprint="9" * 64,
                    captured_at=_NOW,
                    field_set_version=1,
                )
            ),
        }
    )


def test_a_movement_reads_by_date_direction_description_invoice_counterparty_and_amount(
    operation: PinnedAuthorityOperation,
) -> None:
    invoice = _invoice(operation)
    revision = _revision(operation, movements=(_movement(invoice.invoice_id),), invoice_ids=None)

    sources = calculation_report_sources(revision, invoices={invoice.invoice_id: invoice}, language=OutputLanguage.ES)

    (line,) = sources.movements
    assert line.text == f"Cobro · Cobro consultoría · Factura F-7 · Cliente SL · 121,00{_NBSP}€"
    assert str(_YEAR) in line.date_text
    assert sources.invoices == ()
    assert sources.invoices_missing == 0


def test_an_invoice_sourced_return_lists_its_invoices_and_counts_the_ones_gone(
    operation: PinnedAuthorityOperation,
) -> None:
    invoice = _invoice(operation)
    revision = _revision(operation, movements=None, invoice_ids=(invoice.invoice_id, _MISSING_INVOICE_ID))

    sources = calculation_report_sources(revision, invoices={invoice.invoice_id: invoice}, language=OutputLanguage.EN)

    assert sources.movements == ()
    (line,) = sources.invoices
    assert line.text == f"Invoice F-7 · Cliente SL · 121.00{_NBSP}€"
    assert str(_YEAR) in line.date_text
    assert sources.invoices_missing == 1


def test_no_identifier_or_digest_reaches_any_line(operation: PinnedAuthorityOperation) -> None:
    invoice = _invoice(operation)
    revision = _revision(
        operation,
        movements=(_movement(invoice.invoice_id), _movement(_MISSING_INVOICE_ID)),
        invoice_ids=(invoice.invoice_id,),
    )

    for language in OutputLanguage:
        sources = calculation_report_sources(revision, invoices={invoice.invoice_id: invoice}, language=language)
        text = " ".join(line.date_text + " " + line.text for line in (*sources.movements, *sources.invoices))
        for token in (invoice.invoice_id, _MISSING_INVOICE_ID, "1" * 64, "a" * 64, "b" * 64, "d" * 64, "INCOMING"):
            assert token not in text, (language, token)
        assert len(sources.movements) == 2
