"""Manual ledger export serialization tests."""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.export.tabular import ExportSerializationFormat
from cadrumo.application.ledger.actions_export import export_ledger_transactions
from cadrumo.application.ledger.models import LedgerExportCommand, ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventObjectType, BucketEventType
from cadrumo.domain.iva.schema import IvaCategory
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from .....domain.transactions.ledger_walk import every_transaction
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    repositories,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


def test_export_ledger_transactions_serializes_active_bucket_rows_and_emits_event(
    secure_objects: SecureObjectRepository,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                business_classification=BusinessClassification.BUSINESS,
                category_id="office-supplies",
                taxable_base=Decimal("100.00"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("21.00"),
                idempotency_key="export-first",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )
        second = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("250.00"),
                direction=TransactionDirection.INCOMING,
                description="client payment",
                business_classification=BusinessClassification.BUSINESS,
                idempotency_key="export-second",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 31, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    result = export_ledger_transactions(
        LedgerExportCommand(
            every_period=True,
            bucket_id=BUCKET_ID,
            export_format=ExportSerializationFormat.CSV,
            actor="operator-A",
        ),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 5, 10, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )

    parsed = tuple(csv.DictReader(StringIO(result.payload.decode("utf-8-sig")), delimiter=";"))
    assert result.row_count == 2
    assert result.media_type == "text/csv"
    assert result.byte_size == len(result.payload)
    assert len(result.sha256) == 64
    assert [row["Descripción"] for row in parsed] == ["client payment", "material oficina"]
    assert parsed[1]["Base imponible"] == "100,00"
    assert [row.transaction_id for row in result.rows] == [second.ref.transaction_id, first.ref.transaction_id]
    assert (
        every_transaction(transaction_repository, operation=pinned_operation_for_tests()).get(first.ref.transaction_id)
        is not None
    )
    events = event_repository.load().for_bucket(BUCKET_ID)
    assert events[-1].event_type is BucketEventType.LEDGER_TRANSACTION_EXPORTED
    assert events[-1].object_type is BucketEventObjectType.LEDGER_EXPORT
    assert events[-1].object_id == result.export_id
    assert events[-1].payload["row_count"] == "2"
    assert events[-1].payload["sha256"] == result.sha256
    assert events[-1].payload["first_transaction_id"] == second.ref.transaction_id
    assert events[-1].payload["last_transaction_id"] == first.ref.transaction_id
    assert len(events[-1].payload["transaction_ids_sha256"]) == 64


def test_export_ledger_transactions_serializes_iva_category_and_counterparty_country(
    secure_objects: SecureObjectRepository,
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 6),
                amount=Decimal("1000.00"),
                direction=TransactionDirection.INCOMING,
                description="intracommunity client invoice",
                business_classification=BusinessClassification.BUSINESS,
                taxable_base=Decimal("1000.00"),
                iva_rate=Decimal("0.00"),
                iva_amount=Decimal("0.00"),
                iva_category=IvaCategory("intra_community_supply"),
                counterparty_country="DE",
                idempotency_key="export-intracommunity",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 6, 9, 30, tzinfo=UTC),
            operation=pinned_operation_for_tests(),
        )

    exported = export_ledger_transactions(
        LedgerExportCommand(every_period=True, bucket_id=BUCKET_ID, export_format=ExportSerializationFormat.CSV),
        transaction_repository=transaction_repository,
        ledger_state=transaction_repository,
        bucket_event_repository=event_repository,
        occurred_at=datetime(2026, 5, 6, 10, 0, tzinfo=UTC),
        operation=_pinned_operation(),
    )
    text = exported.payload.decode("utf-8-sig")
    reader = csv.DictReader(StringIO(text), delimiter=";")
    assert "Categoría de IVA" in (reader.fieldnames or ())
    assert "País de la contraparte" in (reader.fieldnames or ())
    rows = tuple(reader)

    assert len(rows) == 1
    assert created.ref.transaction_id not in text
    assert rows[0]["Categoría de IVA"] == "Entrega intracomunitaria"
    assert rows[0]["País de la contraparte"] == "DE"
