"""Linking a payment to the received invoice it pays settles the payment's readiness at once.

The invoice carries the base, the cuota and the tipo de IVA; the movement that
pays it is that invoice's payment, so the period's readiness stops asking the
movement for them as soon as the link is written.

Real behaviour throughout: an isolated encrypted profile, the production link
writer and the production period preflight.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.exchange_rate_provider import exchange_rate_provider
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.ledger.actions_manual import link_manual_transaction_invoice
from ....application.ledger.models import ManualLedgerTransactionCommand
from ....application.ledger.preflight import preflight_ledger_tax_readiness
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("28928928-9289-4289-8289-289289289289")
_BUCKET = str(_PROFILE)
_YEAR = filing_year_envelope().horizon
_PAID_ON = date(_YEAR, 11, 3)
_QUARTER = Period.from_year_and_code(_YEAR, "4T")
#: What an unlinked payment is asked for that the invoice it pays carries.
_INVOICE_FIGURES = frozenset({"missing_taxable_base", "missing_iva_amount", "missing_iva_rate"})


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _received(
    objects: SecureObjectRepository, number: str, issued_on: date, *, operation: PinnedAuthorityOperation
) -> str:
    """Store a received invoice of base 1.000,00 and IVA 21 %: 1.210,00 in all."""
    with bundled_indexed_authority().operation() as operation:
        invoice = build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Proveedor Sintetico SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number=number,
            issued_at=issued_on,
            taxable_base=Decimal("1000.00"),
            iva_rate=Decimal("21"),
            currency="EUR",
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )
    repository = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    held = repository.load(operation=operation)
    repository.save(
        InvoiceCatalogue.model_validate({"invoices": {**held.invoices, invoice.invoice_id: invoice}}),
        operation=operation,
    )
    return invoice.invoice_id


def _payment(objects: SecureObjectRepository, key: str, *, operation: PinnedAuthorityOperation) -> str:
    """A business payment of 1.210,00 that states no base, cuota or tipo of its own."""
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=_PAID_ON,
                amount=Decimal("1210.00"),
                direction=TransactionDirection.OUTGOING,
                description=f"PAGO FRA sintetica {key}",
                business_classification=BusinessClassification.BUSINESS,
                category_id="material_oficina",
                idempotency_key=key,
            ),
            ports=ports,
            operation=operation,
        )
    return created.ref.transaction_id


def _asked(objects: SecureObjectRepository, operation: PinnedAuthorityOperation, transaction_id: str) -> set[str]:
    """What the quarter's readiness asks of one movement, as the window's check reads it."""
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        report = preflight_ledger_tax_readiness(
            bucket_id=_BUCKET,
            period=_QUARTER,
            transaction_repository=ports.transaction_repository,
            usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
            invoice_reader=ports.invoice_repository,
            operation=operation,
        )
    return {issue.reason.value for issue in report.issues if issue.transaction_id == transaction_id}


@pytest.mark.parametrize(
    "issued_on",
    [date(_YEAR, 10, 20), date(_YEAR, 9, 20)],
    ids=["invoice-in-the-quarter", "invoice-of-the-quarter-before"],
)
def test_linking_the_payment_to_its_received_invoice_stops_asking_it_for_base_cuota_and_tipo(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, issued_on: date
) -> None:
    invoice_id = _received(objects, "R-201", issued_on, operation=operation)
    payment = _payment(objects, "r-201", operation=operation)
    before = _asked(objects, operation, payment)

    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        link_manual_transaction_invoice(
            bucket_id=_BUCKET, transaction_id=payment, invoice_id=invoice_id, ports=ports, operation=operation
        )

    after = _asked(objects, operation, payment)
    assert before >= _INVOICE_FIGURES, before
    assert not _INVOICE_FIGURES & after, after
