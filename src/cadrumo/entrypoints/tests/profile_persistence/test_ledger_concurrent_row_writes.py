"""Writes to different ledger rows of one profile, made at the same time, all commit.

Each write is guarded on its own row: an add on its row being absent, a link
and an update on the rows they opened being unchanged. None of them holds the
profile for its whole run, so none refuses another that touches other rows.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import UUID

import pytest

from ....adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.exchange_rate_provider import exchange_rate_provider
from ....application.invoices.catalogue_creation import build_catalogue_invoice
from ....application.ledger.actions_manual import link_manual_transaction_invoice
from ....application.ledger.manual_update import update_manual_transaction
from ....application.ledger.models import ManualLedgerTransactionCommand
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.iva.schema import InvoiceKind
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = UUID("00000000-0000-4000-8000-0000000000c7")
_BUCKET = str(_PROFILE)
_DAY = date(filing_year_envelope().floor, 3, 2)


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _command(key: str, *, description: str | None = None) -> ManualLedgerTransactionCommand:
    return ManualLedgerTransactionCommand(
        bucket_id=_BUCKET,
        booked_date=_DAY + timedelta(days=10),
        amount=Decimal("1210.00"),
        direction=TransactionDirection.INCOMING,
        description=description or f"TRANSFERENCIA sintetica {key}",
        business_classification=BusinessClassification.NOT_YET_PROCESSED,
        idempotency_key=key,
    )


def _in_this_context(work: Callable[[], str]) -> Callable[[], str]:
    """Return ``work`` bound to a copy of the calling context, where the profile's key is held."""
    context = copy_context()

    def run() -> str:
        return context.run(work)

    return run


def _add(objects: SecureObjectRepository, key: str, *, operation: PinnedAuthorityOperation) -> str:
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        return create_manual_transaction(_command(key), ports=ports, operation=operation).ref.transaction_id


def test_two_adds_a_link_and_an_unrelated_update_made_together_all_commit(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """Four writers start together on one profile; each row ends as its own writer left it."""
    invoice = build_catalogue_invoice(
        bucket_id=_BUCKET,
        kind=InvoiceKind.ISSUED,
        counterparty_name="Cliente Sintetico SL",
        counterparty_tax_id="B00010157",
        counterparty_country="ES",
        invoice_number="CONC-0001",
        issued_at=_DAY,
        taxable_base=Decimal("1000.00"),
        iva_rate=Decimal("21"),
        currency="EUR",
        rate_provider=exchange_rate_provider(),
        operation=operation,
    )
    InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects).insert_with_secure_object_writes(
        (invoice,), (), operation=operation
    )
    linked_id = _add(objects, "cobro-enlazado", operation=operation)
    updated_id = _add(objects, "cobro-editado", operation=operation)
    together = Barrier(4)

    def link() -> str:
        with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
            together.wait(timeout=30)
            link_manual_transaction_invoice(
                bucket_id=_BUCKET,
                transaction_id=linked_id,
                invoice_id=invoice.invoice_id,
                ports=ports,
                operation=operation,
            )
        return linked_id

    def update() -> str:
        with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
            together.wait(timeout=30)
            return update_manual_transaction(
                transaction_id=updated_id,
                command=_command("cobro-editado", description="TRANSFERENCIA sintetica corregida"),
                ports=ports,
            ).ref.transaction_id

    def add(key: str) -> Callable[[], str]:
        def run() -> str:
            with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
                together.wait(timeout=30)
                return create_manual_transaction(_command(key), ports=ports, operation=operation).ref.transaction_id

        return run

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(_in_this_context(work)) for work in (add("cobro-nuevo-a"), add("cobro-nuevo-b"), link, update)
        ]
        first_new, second_new, _linked, after_update = (future.result(timeout=60) for future in futures)

    ledger = every_transaction(
        TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects), operation=operation
    ).transactions
    assert {first_new, second_new, linked_id, after_update} == set(ledger)
    assert len(ledger) == 4
    assert ledger[linked_id].invoice_id == invoice.invoice_id
    assert ledger[after_update].raw.description == "TRANSFERENCIA sintetica corregida"
    stored_invoice = (
        InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
        .load(operation=operation)
        .invoices[invoice.invoice_id]
    )
    assert stored_invoice.linked_transaction_ids == (linked_id,)
