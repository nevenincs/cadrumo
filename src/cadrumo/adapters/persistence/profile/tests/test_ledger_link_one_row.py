"""Linking and unlinking an invoice reads and writes the one movement it names.

A link changes one movement and one invoice. These tests run both directions
over real encrypted storage with every whole-ledger read made to fail, and show
that a concurrent change to another movement does not refuse the link while a
change to the linked movement does.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....application.ledger.actions_manual import link_manual_transaction_invoice
from .....application.ledger.invoice_unlink import unlink_manual_transaction_invoice
from .....application.ledger.manual_update import update_manual_transaction_fields
from .....application.ledger.models import ManualLedgerTransactionCommand, ManualLedgerTransactionPatch
from .....application.ledger.persistence_ports import LedgerPersistenceConflictError
from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.invoices.models import Invoice
from .....domain.invoices.tests.catalogue_support import build_invoice_catalogue
from .....domain.transactions.enums import TransactionDirection
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..buckets import BucketEventHistoryRepository
from ..invoices import InvoiceCatalogueRepository
from ..transactions import TransactionCatalogueRepository
from .classification_origin_support import BUCKET_ID, synthetic_invoice
from .ledger_action_create_support import ledger_ports_for_test

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_AT = datetime(filing_year_envelope().horizon, 1, 22, 9, 0, tzinfo=UTC)
_ROWS = 12


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=BUCKET_ID) as runtime:
        yield runtime.repository


def _seed(objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation) -> tuple[list[str], Invoice]:
    invoices = InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)
    transactions = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)
    ids: list[str] = []
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=objects,
        transaction_repository=transactions,
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
    ) as ports:
        invoice = synthetic_invoice("SYNTHETIC-ONE-ROW", operation=ports.operation)
        invoices.save(build_invoice_catalogue([invoice]), operation=operation)
        for index in range(_ROWS):
            created = create_manual_transaction(
                ManualLedgerTransactionCommand(
                    bucket_id=BUCKET_ID,
                    booked_date=date(filing_year_envelope().horizon, 1, 2) + timedelta(days=index),
                    amount=Decimal("121.00") + index,
                    direction=TransactionDirection.OUTGOING,
                    description=f"synthetic supplier payment {index}",
                    idempotency_key=f"one-row-{index}",
                ),
                ports=ports,
                operation=operation,
            )
            ids.append(created.ref.transaction_id)
    return ids, invoice


def _refuse_whole_ledger_reads(repository: TransactionCatalogueRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("an invoice link read the whole stored ledger")

    for reader in ("load", "load_revisioned", "load_fully_validated", "_load_catalogue", "_load_index_ids"):
        monkeypatch.setattr(repository, reader, refuse)


def test_link_then_unlink_touch_only_the_named_movement(
    objects: SecureObjectRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids, invoice = _seed(objects, operation=pinned_operation_for_tests())
    transactions = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)
    untouched = transactions.load_by_ids(ids[1:], operation=pinned_operation_for_tests()).transactions
    _refuse_whole_ledger_reads(transactions, monkeypatch)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=objects,
        transaction_repository=transactions,
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        invoice_repository=InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=objects),
    ) as ports:
        linked = link_manual_transaction_invoice(
            bucket_id=BUCKET_ID,
            transaction_id=ids[0],
            invoice_id=invoice.invoice_id,
            actor="synthetic-person",
            ports=ports,
            occurred_at=_AT,
            operation=pinned_operation_for_tests(),
        )
        stored = transactions.load_by_ids((ids[0],), operation=pinned_operation_for_tests()).transactions[ids[0]]
        assert stored.invoice_id == invoice.invoice_id
        assert linked.invoice.linked_transaction_ids == (ids[0],)

        unlinked = unlink_manual_transaction_invoice(
            bucket_id=BUCKET_ID,
            transaction_id=ids[0],
            invoice_id=invoice.invoice_id,
            expected_modified_at=stored.modified_at,
            expected_invoice_linked_transaction_ids=(ids[0],),
            actor="synthetic-person",
            source_command="aeat app ledger unlink",
            ports=ports,
            occurred_at=_AT + timedelta(days=1),
            operation=pinned_operation_for_tests(),
        )

    assert unlinked.transaction.invoice_id is None
    assert unlinked.invoice.linked_transaction_ids == ()
    assert (
        transactions.load_by_ids((ids[0],), operation=pinned_operation_for_tests()).transactions[ids[0]].invoice_id
        is None
    )
    assert transactions.load_by_ids(ids[1:], operation=pinned_operation_for_tests()).transactions == untouched


def test_a_change_to_another_movement_does_not_refuse_the_link_and_a_change_to_the_linked_one_does(
    objects: SecureObjectRepository,
) -> None:
    ids, invoice = _seed(objects, operation=pinned_operation_for_tests())
    transactions = TransactionCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)
    opened = transactions.load_by_ids((ids[0],), operation=pinned_operation_for_tests()).transactions[ids[0]]
    invoices = InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=objects,
        transaction_repository=transactions,
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        invoice_repository=invoices,
    ) as ports:
        for edited in (ids[5], ids[0]):
            update_manual_transaction_fields(
                bucket_id=BUCKET_ID,
                transaction_id=edited,
                patch=ManualLedgerTransactionPatch(group_label="Cierre"),
                actor="synthetic-person",
                source_command="aeat app ledger update",
                ports=ports,
            )
            relinked = opened.model_copy(update={"invoice_id": invoice.invoice_id})
            if edited == ids[5]:
                # Another movement changed: the opened one is still the stored one.
                transactions.replace_link_if_current_with_secure_object_writes(
                    opened, relinked, (), operation=pinned_operation_for_tests()
                )
                opened = transactions.load_by_ids((ids[0],), operation=pinned_operation_for_tests()).transactions[
                    ids[0]
                ]
            else:
                with pytest.raises(LedgerPersistenceConflictError):
                    transactions.replace_link_if_current_with_secure_object_writes(
                        opened, relinked, (), operation=pinned_operation_for_tests()
                    )
