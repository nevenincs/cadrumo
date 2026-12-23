"""Inward tests for catalogue-invoice lifecycle validation.

Encrypted persistence integration for create, update, and remove lives in the
profile-persistence adapter test owner. This module keeps the application
resolution rules and the structural patch contract independent of storage.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from typing import cast, override

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_boundary import authority_context
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.invoices.business_premises import BusinessPremisesLease, SituacionInmueble
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode, rule_finding_words_key
from ....domain.invoices.service import invoice_settlement
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.date_partition import LedgerDatePartition
from ....domain.transactions.models import TransactionCatalogue
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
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
from .catalogue_creation_fakes import (
    in_memory_catalogue_creation_ports,
    in_memory_invoice_correction_commit,
    in_memory_invoice_reader,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET_ID = "20202020-2020-4202-8202-202020202020"
_COUNTERPARTY_CIF = "B00010157"
_ISSUED_AT = date(filing_year_envelope().horizon, 3, 10)


class _FailOnUseTransactionCatalogueReader(InMemoryLedgerReads):
    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        raise AssertionError("this invoice-only correction must not read transactions")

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
        del start, end
        raise AssertionError("this invoice-only correction must not partition transactions")


def _build(invoice_number: str) -> Invoice:
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Papeleria Sol SL",
            counterparty_tax_id=_COUNTERPARTY_CIF,
            counterparty_country="ES",
            invoice_number=invoice_number,
            issued_at=_ISSUED_AT,
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )


def _build_reverse_charge(invoice_number: str) -> Invoice:
    """A service from a supplier outside the EU, recorded with no IVA as the document prints it."""
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Example Software Inc.",
            counterparty_tax_id="US123456789",
            counterparty_country="US",
            invoice_number=invoice_number,
            issued_at=_ISSUED_AT,
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("0"),
            iva_category=IvaCategory("domestic_reverse_charge"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )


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
    with bundled_indexed_authority().operation() as operation:
        built = build_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.ISSUED,
            counterparty_name="Inquilino local SL",
            counterparty_tax_id=_COUNTERPARTY_CIF,
            counterparty_country="ES",
            invoice_number="LEASE-001",
            issued_at=_ISSUED_AT,
            taxable_base=Decimal("100.00"),
            iva_rate=Decimal("21"),
            currency="EUR",
            business_premises_lease=lease,
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )
    original = Invoice.model_validate(
        {**built.model_dump(), "linked_transaction_ids": ("a" * 64,)},
        context=authority_context(_pinned_operation()),
    )
    creation_ports = in_memory_catalogue_creation_ports()
    create_catalogue_invoice(invoice=original, ports=creation_ports)
    lifecycle_ports = CatalogueLifecyclePorts(
        read_ports=InvoiceCatalogueReadPorts(
            invoice_reader=in_memory_invoice_reader(creation_ports),
            transaction_reader=_FailOnUseTransactionCatalogueReader(),
        ),
        invoice_repository=creation_ports.invoice_repository,
        event_repository=creation_ports.event_repository,
        audit_commit=creation_ports.audit_commit,
        documents=creation_ports.documents,
    )

    updated = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(notes="accounting note"),
        ports=lifecycle_ports,
        expected_invoice=original,
        authority=_pinned_operation(),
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
        documents=creation_ports.documents,
    )
    first = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(notes="first editor"),
        ports=lifecycle_ports,
        expected_invoice=original,
        authority=_pinned_operation(),
    )
    event_count = len(creation_ports.event_repository.load().events)

    with pytest.raises(InvoiceValidationError, match="changed since it was opened"):
        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(notes="stale editor"),
            ports=lifecycle_ports,
            expected_invoice=original,
            authority=_pinned_operation(),
        )

    assert creation_ports.invoice_repository.load().get(original.invoice_id) == first.invoice
    assert len(creation_ports.event_repository.load().events) == event_count


def _lifecycle_ports(creation_ports: CatalogueCreationPorts) -> CatalogueLifecyclePorts:
    return CatalogueLifecyclePorts(
        read_ports=cast(InvoiceCatalogueReadPorts, object()),
        invoice_repository=creation_ports.invoice_repository,
        event_repository=creation_ports.event_repository,
        audit_commit=creation_ports.audit_commit,
        documents=creation_ports.documents,
        correction_commit=in_memory_invoice_correction_commit(creation_ports),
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
            authority=_pinned_operation(),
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
        authority=_pinned_operation(),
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


def test_a_stated_rate_gives_a_zero_rated_reverse_charge_invoice_its_self_assessed_cuota() -> None:
    """A foreign service recorded at 0 % corrected to 21 % carries 21.00 of cuota on its 100.00 base."""
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build_reverse_charge("F-0321"), ports=creation_ports).invoice
    assert original.iva_total == Decimal("0.00")

    corrected = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(iva_rate=Decimal("21")),
        ports=_lifecycle_ports(creation_ports),
        authority=_pinned_operation(),
    ).invoice

    assert (corrected.base_total, corrected.iva_total) == (Decimal("100.00"), Decimal("21.00"))
    assert str(corrected.lines[0].iva_rate) == "RATE_21"
    assert invoice_settlement(corrected, authority=_pinned_operation()) == Decimal("100.00")


def test_a_rate_no_law_publishes_is_refused_and_leaves_the_invoice() -> None:
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build("F-0322"), ports=creation_ports).invoice

    with pytest.raises(InvoiceValidationError) as refused:
        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(iva_rate=Decimal("13")),
            ports=_lifecycle_ports(creation_ports),
            authority=_pinned_operation(),
        )

    assert refused.value.translated_message == "application.invoices.creation.errors.unsupported_iva_rate"
    assert creation_ports.invoice_repository.load().get(original.invoice_id) == original


def test_a_base_correction_on_a_one_sided_invoice_link_is_refused() -> None:
    """The displayed link has no reciprocal movement."""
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
            authority=_pinned_operation(),
        )

    assert refused.value.context is not None
    assert refused.value.context["cause"] == "ambiguous_reciprocal_links"
    assert creation_ports.invoice_repository.load().get(original.invoice_id) == original
    assert len(creation_ports.event_repository.load().events) == event_count


def test_a_base_correction_cannot_clear_the_base() -> None:
    with pytest.raises(ValueError, match="taxable_base"):
        CatalogueInvoicePatch(taxable_base=None)


def _build_printed(
    invoice_number: str, *, stated_iva_amount: Decimal | None = None, stated_grand_total: Decimal | None = None
) -> Invoice:
    """A received invoice of 11.12 at 21 %, whose rounded product is 2.34; the paper may state 2.33."""
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Papeleria Sol SL",
            counterparty_tax_id=_COUNTERPARTY_CIF,
            counterparty_country="ES",
            invoice_number=invoice_number,
            issued_at=_ISSUED_AT,
            taxable_base=Decimal("11.12"),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            stated_iva_amount=stated_iva_amount,
            stated_grand_total=stated_grand_total,
            operation=operation,
        )


def test_an_invoice_keeps_the_cuota_and_total_it_prints_within_a_cent_of_base_times_rate() -> None:
    """RD 1619/2012 art. 6.1.j: the invoice states its cuota, so 2.33 is kept where 2.34 would be computed."""
    computed = _build_printed("F-0401")
    printed = _build_printed("F-0402", stated_iva_amount=Decimal("2.33"), stated_grand_total=Decimal("13.45"))

    assert (computed.iva_total, computed.grand_total) == (Decimal("2.34"), Decimal("13.46"))
    assert (printed.base_total, printed.iva_total, printed.grand_total) == (
        Decimal("11.12"),
        Decimal("2.33"),
        Decimal("13.45"),
    )
    assert printed.lines[0].iva_amount == Decimal("2.33")


def test_a_printed_cuota_beyond_a_cent_of_base_times_rate_is_refused_by_its_rule() -> None:
    with pytest.raises(
        InvoiceValidationError,
        match=r"line 1: iva_amount 2\.31 differs from subtotal \* iva_rate 2\.3352 by more than 0\.01",
    ):
        _build_printed("F-0403", stated_iva_amount=Decimal("2.31"))


def test_a_printed_total_that_is_not_the_sum_of_the_figures_is_refused_by_name() -> None:
    with pytest.raises(InvoiceValidationError) as refused:
        _build_printed("F-0404", stated_iva_amount=Decimal("2.33"), stated_grand_total=Decimal("13.46"))

    assert refused.value.translated_message == "application.invoices.creation.errors.stated_total_mismatch"
    assert refused.value.context is not None
    assert (refused.value.context["stated"], refused.value.context["expected"]) == ("13.46", "13.45")
    assert refused.value.context["fields"] == ("grand_total",)


def test_a_corrected_cuota_and_total_keep_the_printed_figures_and_record_the_replaced_id() -> None:
    """A record kept with the computed 2.34 is corrected to the 2.33 and 13.45 the paper prints."""
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build_printed("F-0405"), ports=creation_ports).invoice

    result = update_catalogue_invoice(
        bucket_id=_BUCKET_ID,
        invoice_id=original.invoice_id,
        patch=CatalogueInvoicePatch(iva_amount=Decimal("2.33"), total=Decimal("13.45")),
        ports=_lifecycle_ports(creation_ports),
        authority=_pinned_operation(),
    )

    corrected = result.invoice
    assert (corrected.base_total, corrected.iva_total, corrected.grand_total) == (
        Decimal("11.12"),
        Decimal("2.33"),
        Decimal("13.45"),
    )
    assert corrected.invoice_id != original.invoice_id
    assert result.corrected_from_invoice_id == original.invoice_id
    (event_id,) = result.bucket_event_ids
    event = creation_ports.event_repository.load().events[event_id]
    assert event.object_id == original.invoice_id
    assert event.payload["corrected_invoice_id"] == corrected.invoice_id


@pytest.mark.parametrize(
    ("patch", "refusal"),
    [
        (CatalogueInvoicePatch(iva_amount=Decimal("2.31")), "line_iva_mismatch"),
        (
            CatalogueInvoicePatch(iva_amount=Decimal("2.33"), total=Decimal("13.46")),
            "application.invoices.creation.errors.stated_total_mismatch",
        ),
    ],
)
def test_a_corrected_figure_that_does_not_hold_is_refused_and_writes_nothing(
    patch: CatalogueInvoicePatch, refusal: str
) -> None:
    creation_ports = in_memory_catalogue_creation_ports()
    original = create_catalogue_invoice(invoice=_build_printed("F-0406"), ports=creation_ports).invoice
    event_count = len(creation_ports.event_repository.load().events)

    with pytest.raises(InvoiceValidationError) as refused:
        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=patch,
            ports=_lifecycle_ports(creation_ports),
            authority=_pinned_operation(),
        )

    context = refused.value.context or {}
    assert refusal in (refused.value.translated_message, context.get("finding_code"))
    assert creation_ports.invoice_repository.load().get(original.invoice_id) == original
    assert len(creation_ports.event_repository.load().events) == event_count


def test_a_printed_figure_cannot_be_cleared() -> None:
    with pytest.raises(ValueError, match="iva_amount"):
        CatalogueInvoicePatch(iva_amount=None)
