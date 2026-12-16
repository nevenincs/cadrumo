"""Encrypted profile-persistence integration for catalogue-invoice lifecycle.

The reconciliation catalogue gained ``create`` and ``list`` verbs but no way
to inspect or delete a single record. :func:`resolve_catalogue_invoice` (and
its repository-loading sibling) resolve a full id or an unambiguous prefix to
one :class:`~cadrumo.domain.invoices.Invoice`; :func:`remove_catalogue_invoice`
deletes one record, refusing an invoice that still carries
``linked_transaction_ids`` so the bidirectional link recorded on the
transaction side is never silently orphaned. These tests exercise the services
against the real encrypted :class:`InvoiceCatalogueRepository` (real master-key
provider, real engine) — no mocks.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from .....application.invoices.catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from .....application.invoices.catalogue_lifecycle import (
    CatalogueInvoicePatch,
    remove_catalogue_invoice,
    resolve_catalogue_invoice,
    update_catalogue_invoice,
)
from .....application.invoices.catalogue_selection import InvoiceLookupRefusalReason, InvoiceLookupRefusedError
from .....domain.invoices.enums import InvoiceClass, PaymentStatus, resolve_iva_rate_slot
from .....domain.invoices.errors import InvoiceValidationError
from .....domain.invoices.models import Invoice, InvoiceLine
from .....domain.iva.schema import InvoiceKind
from ....outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..catalogue_creation import (
    build_catalogue_creation_ports,
    build_catalogue_lifecycle_ports,
)
from ..invoices import InvoiceCatalogueRepository

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    """Build and read invoices under the generation-pinned authority production uses."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


_BUCKET_ID = "20202020-2020-4202-8202-202020202020"
_COUNTERPARTY_CIF = "B00010157"


def _build(invoice_number: str, *, linked: tuple[str, ...] = ()) -> Invoice:
    with bundled_indexed_authority().operation() as operation:
        invoice = build_catalogue_invoice(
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
            rate_provider=recorded_ecb_rate_provider(),
            operation=operation,
        )
    if linked:
        invoice = invoice.model_copy(update={"linked_transaction_ids": linked})
    return invoice


def test_resolve_catalogue_invoice_ambiguous_prefix_names_candidates() -> None:
    """A prefix matching more than one invoice is refused, never resolved to the first.

    Content-addressed ids are independent hashes, so the only prefix guaranteed
    to match more than one is one they happen to share. Generate enough invoices
    that two share a leading hex character (~1/16 per pair), then query that
    shared prefix: the resolver must refuse and name both candidates rather than
    silently pick one.
    """
    shared_char, members = _two_invoices_sharing_a_prefix()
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


def _two_invoices_sharing_a_prefix() -> tuple[str, list[Invoice]]:
    """Build invoices until at least two ids share a leading hex character."""
    members: list[Invoice] = []
    seen: dict[str, Invoice] = {}
    for index in range(64):
        invoice = _build(f"2026-{index:04d}")
        head = invoice.invoice_id[0]
        members.append(invoice)
        if head in seen:
            return head, members
        seen[head] = invoice
    raise AssertionError("could not generate two invoices sharing a leading hex character")


def test_remove_catalogue_invoice_deletes_unlinked_record(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    """An unlinked invoice is removed and the updated catalogue persists."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        with bundled_indexed_authority().operation() as operation:
            created = create_catalogue_invoice(
                invoice=build_catalogue_invoice(
                    bucket_id=_BUCKET_ID,
                    kind=InvoiceKind.RECEIVED,
                    counterparty_name="Papeleria Sol SL",
                    counterparty_tax_id=_COUNTERPARTY_CIF,
                    counterparty_country="ES",
                    invoice_number="2026-0142",
                    issued_at=date(2026, 3, 10),
                    taxable_base=Decimal("100.00"),
                    iva_rate=Decimal("21"),
                    currency="EUR",
                    rate_provider=recorded_ecb_rate_provider(),
                    operation=operation,
                ),
                ports=build_catalogue_creation_ports(bucket_id=_BUCKET_ID, operation=operation),
            )
        invoice_id = created.invoice.invoice_id

        # Resolve through the repository before removal to prove the read path.
        lifecycle_ports = build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation)
        resolved = resolve_catalogue_invoice(
            lifecycle_ports.read_ports.invoice_reader.load(operation=operation), invoice_id[:8]
        )
        assert resolved.invoice_id == invoice_id

        result = remove_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=invoice_id[:8],
            ports=lifecycle_ports,
        )
        assert result.invoice.invoice_id == invoice_id

        # The deletion is persisted: a fresh load no longer carries the id.
        reloaded = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID).load(operation=operation)
        assert invoice_id not in reloaded


def test_remove_catalogue_invoice_refuses_linked_record(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """An invoice still linked to transactions is refused, naming the links.

    Deleting it from the catalogue alone would leave the transaction side
    citing a vanished invoice — a one-sided link the consistency check flags.
    """
    transaction_id = "a" * 64  # transaction ids are 64-char lowercase hex digests
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        linked_invoice = _build("2026-0142", linked=(transaction_id,))
        repository = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID)
        repository.save(build_invoice_catalogue([linked_invoice]), operation=operation)

        with pytest.raises(InvoiceValidationError) as exc:
            remove_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                invoice_id=linked_invoice.invoice_id,
                ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
            )
        assert exc.value.translated_message == "application.invoices.lifecycle.errors.remove_linked_invoice"
        assert exc.value.context is not None
        assert exc.value.context["invoice_id"] == linked_invoice.invoice_id
        linked_transaction_ids = exc.value.context["linked_transaction_ids"]
        assert isinstance(linked_transaction_ids, str)
        assert transaction_id in linked_transaction_ids

        # The refusal left the record intact — nothing was deleted.
        reloaded = repository.load(operation=operation)
        assert linked_invoice.invoice_id in reloaded


def _linked_invoice(bucket_id: str, authority: GovernedFactSource):
    """A persisted invoice already bound to a transaction."""
    from datetime import date as _date

    from .....domain.invoices.models import derive_invoice_id

    kind = InvoiceKind.RECEIVED
    number = "UPD-2026-001"
    issued = _date(2026, 6, 1)
    tax_id = "B00010157"
    return Invoice(
        invoice_id=derive_invoice_id(
            kind=kind,
            invoice_number=number,
            issued_at=issued,
            counterparty_tax_id=tax_id,
            currency="EUR",
            grand_total=Decimal("121.00"),
        ),
        bucket_id=bucket_id,
        kind=kind,
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        invoice_number=number,
        issued_at=issued,
        counterparty_name="Papeleria Sol SL",
        counterparty_tax_id=tax_id,
        counterparty_country="ES",
        base_total=Decimal("100.00"),
        iva_total=Decimal("21.00"),
        grand_total=Decimal("121.00"),
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Material",
                quantity=Decimal("1"),
                unit_price=Decimal("100.00"),
                subtotal=Decimal("100.00"),
                iva_rate=resolve_iva_rate_slot(Decimal("21"), date.today(), authority=authority),
                iva_amount=Decimal("21.00"),
            ),
        ),
        payment_status=PaymentStatus.PENDING,
        linked_transaction_ids=("e" * 64,),
    )


def test_a_correction_keeps_the_invoice_id_and_its_transaction_links(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The canonical update corrects in place without re-keying the record.

    This is the property the whole verb exists to provide. The canonical
    invoice id is content-addressed, so any operation that changed an identity
    field would mint a different id and strand every transaction already bound
    to the old one. The patch model excludes those fields entirely, so a
    correction cannot re-key the record even by mistake.

    The links are asserted explicitly rather than assumed: they are why this
    aggregate is the reconciliation authority, and an update that dropped them
    would sever a bidirectional binding the operator never asked to break.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        original = _linked_invoice(_BUCKET_ID, authority=operation)
        repo = InvoiceCatalogueRepository(objects=profile.repository)
        repo.save(build_invoice_catalogue((original,)), operation=operation)

        result = update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(
                counterparty_name="Papeleria Sol SLU",
                notes="Razon social corregida.",
            ),
            ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
            authority=operation,
        )
        restored = (
            InvoiceCatalogueRepository(objects=profile.repository).load(operation=operation).get(original.invoice_id)
        )

    assert restored is not None
    assert restored.invoice_id == original.invoice_id
    assert restored.counterparty_name == "Papeleria Sol SLU"
    assert restored.notes == "Razon social corregida."
    assert restored.linked_transaction_ids == ("e" * 64,)
    # Untouched fields keep their stored value: a correction never has to
    # restate the whole record.
    assert restored.grand_total == Decimal("121.00")
    # The record-lifecycle stamp records WHEN it was corrected.
    assert restored.updated_at is not None
    assert result.bucket_event_ids != ()


def test_explicit_clear_removes_optional_payment_id_but_omission_preserves_other_fields(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        original = _linked_invoice(_BUCKET_ID, authority=operation).model_copy(update={"payment_id": "b" * 64})
        repo = InvoiceCatalogueRepository(objects=profile.repository)
        repo.save(build_invoice_catalogue((original,)), operation=operation)

        update_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            invoice_id=original.invoice_id,
            patch=CatalogueInvoicePatch(payment_id=None),
            ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
            authority=operation,
        )
        restored = repo.load(operation=operation).get(original.invoice_id)

    assert restored is not None
    assert restored.payment_id is None
    assert restored.counterparty_name == original.counterparty_name
    assert restored.linked_transaction_ids == original.linked_transaction_ids


def test_explicit_clear_of_required_counterparty_refuses_before_mutation(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        original = _linked_invoice(_BUCKET_ID, authority=operation)
        repo = InvoiceCatalogueRepository(objects=profile.repository)
        repo.save(build_invoice_catalogue((original,)), operation=operation)

        with pytest.raises((InvoiceValidationError, ValidationError)):
            update_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                invoice_id=original.invoice_id,
                patch=CatalogueInvoicePatch(counterparty_name=None),
                ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
                authority=operation,
            )

        assert repo.load(operation=operation).get(original.invoice_id) == original


def test_a_correction_that_breaks_an_invariant_refuses(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """The corrected record is re-validated in full, not patched blindly.

    A retención cannot exceed the base it is withheld from. Merging a patch
    without re-validating would persist an invoice whose own invariants it
    violates -- and the persistence boundary would then refuse to load it,
    turning a correctable input error into an unreadable record.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        original = _linked_invoice(_BUCKET_ID, authority=operation)
        repo = InvoiceCatalogueRepository(objects=profile.repository)
        repo.save(build_invoice_catalogue((original,)), operation=operation)

        with pytest.raises((InvoiceValidationError, ValidationError)):
            update_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                invoice_id=original.invoice_id,
                patch=CatalogueInvoicePatch(retention_amount=Decimal("500.00")),
                ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
                authority=operation,
            )


def test_an_empty_correction_refuses(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """A patch stating no change is an operator error, not a no-op.

    Accepting it would emit an UPDATED audit event for a record nothing
    changed on, which pollutes the trail the event exists to provide.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        original = _linked_invoice(_BUCKET_ID, authority=operation)
        repo = InvoiceCatalogueRepository(objects=profile.repository)
        repo.save(build_invoice_catalogue((original,)), operation=operation)

        with pytest.raises(InvoiceValidationError) as exc:
            update_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                invoice_id=original.invoice_id,
                patch=CatalogueInvoicePatch(),
                ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
                authority=operation,
            )
        assert exc.value.translated_message == "application.invoices.lifecycle.errors.empty_invoice_patch"


def test_no_lifecycle_refusal_carries_an_authored_sentence(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """Every refusal this module raises resolves from the catalogue, never from source.

    The sibling tests pin each refusal's key and facts, which stays green even
    if an authored English sentence is passed alongside the key: message
    resolution prefers the key, so the prose hides. It does not stay hidden
    everywhere — ``str(exc)`` prefers the positional message, so an authored
    sentence still reaches tracebacks, logs, and every boundary that renders the
    exception directly, in every locale.

    This drives all five refusals and asserts the absence rather than the
    identity: with no authored message, ``str(exc)`` degrades to the key, and
    the operator-facing text comes from the catalogue. Re-introducing prose at
    any of the five raise sites makes ``str(exc)`` that sentence and fails here.
    """
    from .....core.errors.error_codes import resolve_error_message

    transaction_id = "b" * 64
    catalogue = build_invoice_catalogue([_build("2026-0142")])
    shared_char, members = _two_invoices_sharing_a_prefix()

    raised: list[InvoiceLookupRefusedError | InvoiceValidationError] = []
    for query, expected_reason in (
        ("   ", InvoiceLookupRefusalReason.REQUIRED),
        ("deadbeefdeadbeef", InvoiceLookupRefusalReason.NOT_FOUND),
    ):
        with pytest.raises(InvoiceLookupRefusedError) as exc:
            resolve_catalogue_invoice(catalogue, query)
        assert exc.value.reason is expected_reason
        raised.append(exc.value)

    ambiguous_catalogue = build_invoice_catalogue(members)
    with pytest.raises(InvoiceLookupRefusedError) as ambiguous:
        resolve_catalogue_invoice(ambiguous_catalogue, shared_char)
    expected_candidates = tuple(
        invoice.invoice_id for invoice in ambiguous_catalogue.values() if invoice.invoice_id.startswith(shared_char)
    )
    assert ambiguous.value.reason is InvoiceLookupRefusalReason.AMBIGUOUS
    assert ambiguous.value.candidate_ids == expected_candidates
    raised.append(ambiguous.value)

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID):
        linked_invoice = _build("2026-0143", linked=(transaction_id,))
        repository = InvoiceCatalogueRepository(bucket_id=_BUCKET_ID)
        repository.save(build_invoice_catalogue([linked_invoice]), operation=operation)

        with pytest.raises(InvoiceValidationError) as linked:
            remove_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                invoice_id=linked_invoice.invoice_id,
                ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
            )
        raised.append(linked.value)

        with pytest.raises(InvoiceValidationError) as empty_patch:
            update_catalogue_invoice(
                bucket_id=_BUCKET_ID,
                invoice_id=linked_invoice.invoice_id,
                patch=CatalogueInvoicePatch(),
                ports=build_catalogue_lifecycle_ports(bucket_id=_BUCKET_ID, operation=operation),
                authority=operation,
            )
        raised.append(empty_patch.value)

    assert len({error.translated_message for error in raised}) == len(raised)
    for error in raised:
        key = error.translated_message
        assert key is not None
        assert str(error) == key, f"{key} carries an authored sentence: {str(error)!r}"
        rendered = resolve_error_message(error)
        assert rendered and rendered != key, f"{key} does not resolve in the default catalogue"
