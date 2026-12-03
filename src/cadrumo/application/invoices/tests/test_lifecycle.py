"""Inward tests for catalogue-invoice lifecycle validation.

Encrypted persistence integration for create, update, and remove lives in the
profile-persistence adapter test owner. This module keeps the application
resolution rules and the structural patch contract independent of storage.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import cast

import pytest

from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....domain.invoices.business_premises import BusinessPremisesLease, SituacionInmueble
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode, rule_finding_words_key
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.models import TransactionCatalogue
from ...exchange_rate_provider import exchange_rate_provider
from ..catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from ..catalogue_creation_ports import CatalogueCreationPorts
from ..catalogue_lifecycle import (
    CatalogueInvoicePatch,
    resolve_catalogue_invoice,
    update_catalogue_invoice,
)
from ..catalogue_lifecycle_ports import CatalogueLifecyclePorts
from ..catalogue_reads_ports import InvoiceCatalogueReadPorts
from ..catalogue_selection import InvoiceLookupRefusalReason, InvoiceLookupRefusedError
from .catalogue_creation_fakes import in_memory_catalogue_creation_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "20202020-2020-4202-8202-202020202020"
_COUNTERPARTY_CIF = "B00010157"


class _FailOnUseTransactionCatalogueReader:
    def load(self) -> TransactionCatalogue:
        raise AssertionError("this invoice-only correction must not read transactions")

    def partition_by_date_range(self, start: date, end: date) -> LedgerDatePartition:
        del start, end
        raise AssertionError("this invoice-only correction must not partition transactions")


def _build(invoice_number: str) -> Invoice:
    return build_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        kind=InvoiceKind.RECEIVED,
        counterparty_name="Papeleria Sol SL",
        counterparty_tax_id=_COUNTERPARTY_CIF,
        counterparty_country="ES",
        invoice_number=invoice_number,
        issued_at=date(2026, 3, 10),
        taxable_base=Decimal("100.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        rate_provider=exchange_rate_provider(),
    )


class _NoSealedRevisions:
    """A profile no revision has been sealed in."""

    def sealed_revisions(self) -> tuple[()]:
        return ()


def test_resolve_catalogue_invoice_by_full_id_and_unambiguous_prefix() -> None:
    """An exact id wins, and a prefix matching exactly one invoice resolves."""
    invoice = _build("2026-0142")
    catalogue = build_invoice_catalogue([invoice])

    assert resolve_catalogue_invoice(catalogue, invoice.invoice_id) == invoice
    assert resolve_catalogue_invoice(catalogue, invoice.invoice_id[:8]) == invoice


def test_resolve_catalogue_invoice_blank_id_refused() -> None:
    """A blank id is refused with the typed required-id error, not a miss."""
    catalogue = build_invoice_catalogue([_build("2026-0142")])
    with pytest.raises(InvoiceLookupRefusedError) as exc:
        resolve_catalogue_invoice(catalogue, "   ")
    assert exc.value.reason is InvoiceLookupRefusalReason.REQUIRED
    assert exc.value.invoice_id == ""
    assert exc.value.candidate_ids == ()
    assert exc.value.translated_message == "application.invoices.lifecycle.errors.invoice_id_required"


def test_resolve_catalogue_invoice_not_found_names_the_id() -> None:
    """An id matching no invoice raises the localized not-found error with context."""
    catalogue = build_invoice_catalogue([_build("2026-0142")])
    with pytest.raises(InvoiceLookupRefusedError) as exc:
        resolve_catalogue_invoice(catalogue, "deadbeefdeadbeef")
    assert exc.value.reason is InvoiceLookupRefusalReason.NOT_FOUND
    assert exc.value.invoice_id == "deadbeefdeadbeef"
    assert exc.value.candidate_ids == ()
    assert exc.value.translated_message == "application.invoices.lifecycle.errors.invoice_not_found"
    assert exc.value.context == {"invoice_id": "deadbeefdeadbeef"}


def test_resolve_catalogue_invoice_ambiguous_prefix_names_candidates() -> None:
    """A prefix matching more than one invoice is refused, never first-wins."""
    members: list[Invoice] = []
    seen: dict[str, Invoice] = {}
    for index in range(64):
        invoice = _build(f"2026-{index:04d}")
        head = invoice.invoice_id[0]
        members.append(invoice)
        if head in seen:
            shared_char = head
            break
        seen[head] = invoice
    else:
        raise AssertionError("could not generate two invoices sharing a leading hex character")

    catalogue = build_invoice_catalogue(members)
    with pytest.raises(InvoiceLookupRefusedError) as exc:
        resolve_catalogue_invoice(catalogue, shared_char)
    expected_candidates = tuple(
        invoice.invoice_id for invoice in catalogue.values() if invoice.invoice_id.startswith(shared_char)
    )
    assert exc.value.reason is InvoiceLookupRefusalReason.AMBIGUOUS
    assert exc.value.invoice_id == shared_char
    assert exc.value.candidate_ids == expected_candidates
    assert exc.value.translated_message == "application.invoices.lifecycle.errors.ambiguous_invoice_prefix"
    assert exc.value.context == {"invoice_id": shared_char, "candidates": ", ".join(expected_candidates)}


def test_the_patch_model_cannot_express_an_identity_change() -> None:
    """Identity-bearing fields are absent from the correction payload."""
    identity_fields = {
        "kind",
        "invoice_number",
        "issued_at",
        "counterparty_tax_id",
        "currency",
        "base_total",
        "iva_total",
        "grand_total",
        "recargo_amount",
        "lines",
    }

    assert identity_fields.isdisjoint(set(CatalogueInvoicePatch.model_fields))


def test_unrelated_invoice_update_preserves_the_nested_lease_and_stable_identity() -> None:
    lease = BusinessPremisesLease(
        situacion_inmueble=SituacionInmueble.SPAIN_OTHER_THAN_BASQUE_NAVARRE,
        referencia_catastral="9872023VH5797S0001WX",
    )
    built = build_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        kind=InvoiceKind.ISSUED,
        counterparty_name="Inquilino local SL",
        counterparty_tax_id=_COUNTERPARTY_CIF,
        counterparty_country="ES",
        invoice_number="LEASE-001",
        issued_at=date(2026, 3, 10),
        taxable_base=Decimal("100.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        business_premises_lease=lease,
        rate_provider=exchange_rate_provider(),
    )
    original = Invoice.model_validate({**built.model_dump(), "linked_transaction_ids": ("a" * 64,)})
    creation_ports = in_memory_catalogue_creation_ports()
    create_catalogue_invoice(invoice=original, ports=creation_ports)
    lifecycle_ports = CatalogueLifecyclePorts(
        read_ports=InvoiceCatalogueReadPorts(
            invoice_reader=creation_ports.invoice_repository,
            transaction_reader=_FailOnUseTransactionCatalogueReader(),
        ),
        invoice_repository=creation_ports.invoice_repository,
        event_repository=creation_ports.event_repository,
        audit_commit=creation_ports.audit_commit,
        sealed_revisions=_NoSealedRevisions(),
        documents=creation_ports.documents,
    )

    updated = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(notes="accounting note"),
        ports=lifecycle_ports,
        expected_invoice=original,
    ).invoice

    assert updated.invoice_id == original.invoice_id
    assert updated.business_premises_lease == lease
    assert updated.linked_transaction_ids == original.linked_transaction_ids


def test_stale_invoice_baseline_refuses_before_catalogue_and_audit_mutation() -> None:
    """A second editor cannot overwrite a note changed since its view opened."""
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build("2026-0142"), ports=creation_ports).invoice
    lifecycle_ports = CatalogueLifecyclePorts(
        read_ports=cast(InvoiceCatalogueReadPorts, object()),
        invoice_repository=creation_ports.invoice_repository,
        event_repository=creation_ports.event_repository,
        audit_commit=creation_ports.audit_commit,
        sealed_revisions=_NoSealedRevisions(),
        documents=creation_ports.documents,
    )
    first = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(notes="first editor"),
        ports=lifecycle_ports,
        expected_invoice=original,
    )
    event_count = len(creation_ports.event_repository.load().events)

    with pytest.raises(InvoiceValidationError, match="changed since it was opened"):
        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(notes="stale editor"),
            ports=lifecycle_ports,
            expected_invoice=original,
        )

    assert creation_ports.invoice_repository.load().get(original.invoice_id) == first.invoice
    assert len(creation_ports.event_repository.load().events) == event_count


def _lifecycle_ports(creation_ports: CatalogueCreationPorts) -> CatalogueLifecyclePorts:
    return CatalogueLifecyclePorts(
        read_ports=cast(InvoiceCatalogueReadPorts, object()),
        invoice_repository=creation_ports.invoice_repository,
        event_repository=creation_ports.event_repository,
        audit_commit=creation_ports.audit_commit,
        sealed_revisions=_NoSealedRevisions(),
        documents=creation_ports.documents,
    )


def test_an_operation_date_added_without_its_role_is_refused_in_served_words_and_writes_nothing() -> None:
    """LIVA art. 75 needs the role the date answers; a correction cannot add the date alone."""
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build("F-0142"), ports=creation_ports).invoice
    event_count = len(creation_ports.event_repository.load().events)

    with pytest.raises(InvoiceValidationError) as refused:
        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(operation_date=original.issued_at - timedelta(days=1)),
            ports=_lifecycle_ports(creation_ports),
        )

    assert refused.value.translated_message == rule_finding_words_key(
        InvoiceRuleFindingCode.OPERATION_DATE_ROLE_MISMATCH
    )
    assert refused.value.context is not None
    assert refused.value.context["rule_finding_code"] == InvoiceRuleFindingCode.OPERATION_DATE_ROLE_MISMATCH.value
    assert creation_ports.invoice_repository.load().get(original.invoice_id) == original
    assert len(creation_ports.event_repository.load().events) == event_count


def test_a_corrected_base_recomputes_the_cuota_at_the_line_rate_and_records_the_replaced_id() -> None:
    """A base entered as 100.00 at 21 % corrected to 120.00 carries 25.20 of cuota and 145.20 in all."""
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build("F-0307"), ports=creation_ports).invoice

    result = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(taxable_base=Decimal("120.00")),
        ports=_lifecycle_ports(creation_ports),
    )

    corrected = result.invoice
    assert (corrected.base_total, corrected.iva_total, corrected.grand_total) == (
        Decimal("120.00"),
        Decimal("25.20"),
        Decimal("145.20"),
    )
    (line,) = corrected.lines
    assert (line.subtotal, line.iva_amount, line.iva_rate) == (
        Decimal("120.00"),
        Decimal("25.20"),
        original.lines[0].iva_rate,
    )
    assert corrected.invoice_id != original.invoice_id
    stored = creation_ports.invoice_repository.load()
    assert stored.get(original.invoice_id) is None
    assert stored.get(corrected.invoice_id) == corrected
    (event_id,) = result.bucket_event_ids
    event = creation_ports.event_repository.load().events[event_id]
    assert event.object_id == original.invoice_id
    assert event.payload["corrected_invoice_id"] == corrected.invoice_id


def test_a_base_correction_on_a_linked_invoice_is_refused_and_writes_nothing() -> None:
    """A transaction link names the old id, so re-identifying the invoice would strand it."""
    creation_ports = in_memory_catalogue_creation_ports()
    built = _build("F-0308")
    linked = Invoice.model_validate({**built.model_dump(), "linked_transaction_ids": ("a" * 64,)})
    original = create_catalogue_invoice(invoice=linked, ports=creation_ports).invoice
    event_count = len(creation_ports.event_repository.load().events)

    with pytest.raises(InvoiceValidationError) as refused:
        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(taxable_base=Decimal("120.00")),
            ports=_lifecycle_ports(creation_ports),
        )

    assert refused.value.translated_message == "application.invoices.lifecycle.errors.base_correction_linked_invoice"
    assert creation_ports.invoice_repository.load().get(original.invoice_id) == original
    assert len(creation_ports.event_repository.load().events) == event_count


def test_a_base_correction_cannot_clear_the_base() -> None:
    with pytest.raises(ValueError, match="taxable_base"):
        CatalogueInvoicePatch(taxable_base=None)
