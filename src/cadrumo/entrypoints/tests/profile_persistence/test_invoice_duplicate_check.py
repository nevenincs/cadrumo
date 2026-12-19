"""The duplicate check names the stored invoice's own number and says whether it is the document's number."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from ....adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.invoices.catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from ....application.invoices.duplicate_check_operation import (
    LEDGER_INVOICE_DUPLICATE_OPERATION_DEFINITION_ID,
    LedgerInvoiceDuplicateExecutionResult,
    LedgerInvoiceDuplicateExecutor,
    LedgerInvoiceDuplicateRequest,
    LedgerInvoiceDuplicateResult,
)
from ....application.operations.models import OperationRequest
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.operations import profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind
from ...invoice_inspection_composition import build_invoice_inspection_read_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "d0c5d0c5-0000-4000-8000-0000000000d1"
_SUPPLIER_TAX_ID = "B00015016"
_TOTAL = "242.00"


@pytest.fixture
def stored_profile(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _issued() -> date:
    return date(filing_year_envelope().horizon, 2, 15)


def _store(invoice_number: str, *, operation: PinnedAuthorityOperation) -> str:
    ports = build_catalogue_creation_ports(bucket_id=_BUCKET, operation=operation)
    invoice = build_catalogue_invoice(
        bucket_id=_BUCKET,
        kind=InvoiceKind.RECEIVED,
        counterparty_name="Proveedor Ejemplo SL",
        counterparty_tax_id=_SUPPLIER_TAX_ID,
        counterparty_country="ES",
        invoice_number=invoice_number,
        issued_at=_issued(),
        taxable_base=Decimal("200.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        rate_provider=ports.rate_provider,
        operation=operation,
    )
    return create_catalogue_invoice(invoice=invoice, ports=ports).invoice.invoice_id


def _asked(invoice_number: str | None, *, operation: PinnedAuthorityOperation) -> LedgerInvoiceDuplicateResult:
    operands = RecordingOperands("0" * 64)
    request = OperationRequest[LedgerInvoiceDuplicateRequest](
        definition_id=LEDGER_INVOICE_DUPLICATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=LedgerInvoiceDuplicateRequest(
            profile_id=UUID(_BUCKET),
            kind=InvoiceKind.RECEIVED,
            invoice_number=invoice_number,
            counterparty_tax_id=_SUPPLIER_TAX_ID,
            invoice_date=_issued().isoformat(),
            grand_total=_TOTAL,
        ),
    )
    context = executor_context(
        LEDGER_INVOICE_DUPLICATE_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    asyncio.run(LedgerInvoiceDuplicateExecutor(build_invoice_inspection_read_ports).execute(request, context))
    (stored,) = operands.stored
    assert isinstance(stored, LedgerInvoiceDuplicateExecutionResult)
    return stored.result


def test_a_different_number_of_the_same_party_day_and_total_is_another_invoice(
    stored_profile: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    del stored_profile
    _store("N1", operation=operation)

    answer = _asked("N2", operation=operation)

    assert (answer.invoice_id, answer.basis, answer.matched_invoice_number, answer.same_number) == (
        None,
        None,
        None,
        False,
    )


def test_an_unnumbered_document_of_the_same_party_day_and_total_names_the_stored_number(
    stored_profile: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    del stored_profile
    first = _store("N1", operation=operation)

    answer = _asked(None, operation=operation)

    assert (answer.invoice_id, answer.basis, answer.matched_invoice_number, answer.same_number) == (
        first,
        "party_day_total",
        "N1",
        False,
    )


def test_the_stored_number_asked_again_is_the_same_number(
    stored_profile: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    del stored_profile
    first = _store("N1", operation=operation)

    answer = _asked("n-1", operation=operation)

    assert (answer.invoice_id, answer.basis, answer.matched_invoice_number, answer.same_number) == (
        first,
        "number",
        "N1",
        True,
    )


def test_no_stored_invoice_answers_with_no_number_and_no_sameness(
    stored_profile: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    del stored_profile

    answer = _asked("N1", operation=operation)

    assert (answer.invoice_id, answer.basis, answer.matched_invoice_number, answer.same_number) == (
        None,
        None,
        None,
        False,
    )
